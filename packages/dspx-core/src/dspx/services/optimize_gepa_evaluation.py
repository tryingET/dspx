# summary: "Builds GEPA evaluation examples and scores predictions with per-output feedback."
# read_when:
#   - "Changing optimizer dataset loading, evaluation examples, or GEPA metrics."

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple


@contextmanager
def suppress_leaked_tqdm_monitor() -> Iterator[None]:
    """Prevent in-process GEPA runs from leaking a TMonitor thread or clearing outer bars."""
    try:
        from tqdm.std import tqdm as tqdm_cls
    except Exception:
        yield
        return
    prior_monitor = getattr(tqdm_cls, "monitor", None)
    prior_interval = getattr(tqdm_cls, "monitor_interval", 10)
    prior_instances = tuple(getattr(tqdm_cls, "_instances", ()))
    if prior_monitor is None:
        tqdm_cls.monitor_interval = 0
    try:
        yield
    finally:
        if prior_monitor is None:
            tqdm_cls.monitor_interval = prior_interval
            monitor = getattr(tqdm_cls, "monitor", None)
            if monitor is not None:
                monitor.exit()
                tqdm_cls.monitor = None
        elif prior_instances:
            instances = getattr(tqdm_cls, "_instances", None)
            if instances is not None:
                for bar in prior_instances:
                    instances.add(bar)


def _load_records(path: Path, *, nrows: Optional[int] = None) -> List[Dict[str, Any]]:
    from dspx.adapters.datasets import CSVDataset, ParquetDataset

    lower = path.name.lower()
    if lower.endswith(".csv"):
        return CSVDataset(path, nrows=nrows).load()
    if lower.endswith(".parquet"):
        return ParquetDataset(path, nrows=nrows).load()
    raise ValueError("Unsupported dataset type (expected .csv or .parquet)")


def _make_examples(
    records: Iterable[Dict[str, Any]],
    *,
    input_keys: List[str],
    output_keys: List[str],
) -> List[object]:
    import dspy

    out: List[object] = []
    for i, r in enumerate(records):
        missing = [k for k in ([*input_keys, *output_keys]) if k not in r]
        if missing:
            raise KeyError(f"Missing keys {missing} at row {i}")
        ex = dspy.Example(**{k: r[k] for k in ([*input_keys, *output_keys])})
        ex = ex.with_inputs(*input_keys)
        out.append(ex)
    return out


def _tokenize(s: str) -> List[str]:
    import re

    return [t for t in re.findall(r"[A-Za-z0-9_]+", s.lower()) if t]


def _f1_score(gold: str, pred: str) -> float:
    from collections import Counter

    g = _tokenize(gold)
    p = _tokenize(pred)
    if not g and not p:
        return 1.0
    if not g or not p:
        return 0.0
    cg = Counter(g)
    cp = Counter(p)
    overlap = sum((cg & cp).values())
    prec = overlap / max(1, len(p))
    rec = overlap / max(1, len(g))
    if prec + rec == 0.0:
        return 0.0
    return 2.0 * prec * rec / (prec + rec)


def _trace_hint(pred_trace: object) -> str:
    if pred_trace is None:
        return ""
    for attr in ("steps", "events", "trace"):
        try:
            v = getattr(pred_trace, attr, None)
            if isinstance(v, list):
                return f" trace_{attr}_len={len(v)}"
        except Exception:
            pass
    return " trace=1"


def _default_gepa_metric(
    output_keys: List[str],
    *,
    metric_name: str,
    output_weights: Dict[str, float],
    normalize_output: Optional[
        Callable[[str, str, str, Optional[str], object], Tuple[str, str]]
    ],
):
    from dspy.teleprompt.gepa.gepa_utils import ScoreWithFeedback

    def metric_fn(gold, pred, *args, **kwargs):
        # DSPy metric call conventions vary by version:
        # - newer: metric(gold, pred)
        # - older/GEPA: metric(gold, pred, trace, pred_name, pred_trace)
        pred_name = None
        pred_trace = None
        try:
            if len(args) >= 3:
                _trace, pred_name, pred_trace = args[0], args[1], args[2]
            else:
                pred_name = kwargs.get("pred_name")
                pred_trace = kwargs.get("pred_trace")
                _trace = kwargs.get("trace")
        except Exception:
            pass
        weighted = 0.0
        weight_sum = 0.0
        feedback_lines: List[str] = []
        for k in output_keys:
            try:
                gold_val = getattr(gold, k)
            except Exception:
                gold_val = gold[k]
            try:
                pred_val = getattr(pred, k)
            except Exception:
                pred_val = pred.get(k) if hasattr(pred, "get") else None

            g = str(gold_val).strip()
            p = str(pred_val).strip() if pred_val is not None else ""

            if normalize_output is not None:
                try:
                    g, p = normalize_output(k, g, p, pred_name, pred_trace)
                except Exception:
                    # Best-effort; normalizers must not break optimization.
                    pass

            if metric_name == "exact":
                s = 1.0 if p == g else 0.0
            elif metric_name == "contains":
                s = 1.0 if (g.lower() in p.lower()) else 0.0
            elif metric_name == "f1":
                s = _f1_score(g, p)
            else:
                raise ValueError("metric must be one of: exact, contains, f1")

            w = float(output_weights.get(k, 1.0))
            if w < 0:
                raise ValueError("output weights must be >= 0")
            weighted += w * float(s)
            weight_sum += w
            if s >= 0.999:
                feedback_lines.append(f"{k}: ok")
            else:
                feedback_lines.append(f"{k}: expected={g!r} got={p!r}")

        score = weighted / weight_sum if weight_sum > 0 else 0.0
        prefix = f"predictor={pred_name}" if pred_name else "predictor=<program>"
        fb = f"{prefix}{_trace_hint(pred_trace)} " + " ; ".join(feedback_lines)
        return ScoreWithFeedback(score=float(score), feedback=fb)

    return metric_fn
