import numpy as np
from scipy.stats import t


def interval(series):
    a = np.array([x for x in series if x is not None and np.isfinite(x)], float)
    n = len(a)
    return (
        float(a.mean()) if n else None,
        n,
        float(t.ppf(0.975, n - 1) * a.std(ddof=1) / np.sqrt(n)) if n >= 2 else None,
    )


def scan(ms, means):
    pairs = [
        (m, x)
        for m, x in zip(ms, means, strict=True)
        if x is not None and np.isfinite(x)
    ]
    passed = [m for m, x in pairs if x >= 0.95 - 1e-12]
    peak = max((x for m, x in pairs), default=None)
    return dict(
        m95=min(passed, default=None),
        peak=peak,
        peak_m=min((m for m, x in pairs if x == peak), default=None),
    )
