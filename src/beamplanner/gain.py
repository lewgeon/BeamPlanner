from __future__ import annotations

import math
from typing import Any

from beamplanner_status import KNOWN, UNKNOWN
from .models import GainResult
from .utils import inverse2


REFERENCE_PRIOR = {
    "sigma_range_m": 10_000.0,
    "sigma_range_rate_mps": 1.0,
    "correlation": 0.0,
}
REFERENCE_GAIN_NATS = 20.0


def _cholesky2(matrix: list[list[float]]) -> list[list[float]]:
    a, b = matrix[0]
    _, d = matrix[1]
    if a <= 0:
        raise ValueError("矩阵非正定")
    l11 = math.sqrt(a)
    l21 = b / l11
    l22_sq = d - l21 * l21
    if l22_sq <= 0:
        raise ValueError("矩阵非正定")
    return [[l11, 0.0], [l21, math.sqrt(l22_sq)]]


def covariance_from_prior(prior: dict[str, Any]) -> list[list[float]] | None:
    correlation = prior.get("correlation")
    if type(correlation) is bool:
        return None
    try:
        sr = float(prior.get("sigma_range_m"))
        sv = float(prior.get("sigma_range_rate_mps"))
        rho = float(correlation)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (0 < sr < math.inf and 0 < sv < math.inf and -1 < rho < 1):
        return None
    return [[sr * sr, rho * sr * sv], [rho * sr * sv, sv * sv]]


def compute_gain(prior: list[list[float]], noise: list[list[float]]) -> GainResult:
    try:
        l = _cholesky2(prior)
        r_inv = inverse2(noise)
        ltr = [
            [l[0][0] * r_inv[0][0] + l[1][0] * r_inv[1][0], l[0][0] * r_inv[0][1] + l[1][0] * r_inv[1][1]],
            [l[1][1] * r_inv[1][0], l[1][1] * r_inv[1][1]],
        ]
        middle = [
            [ltr[0][0] * l[0][0] + ltr[0][1] * l[1][0], ltr[0][1] * l[1][1]],
            [ltr[1][0] * l[0][0] + ltr[1][1] * l[1][0], ltr[1][1] * l[1][1]],
        ]
        matrix = [[1.0 + middle[0][0], middle[0][1]], [middle[1][0], 1.0 + middle[1][1]]]
        det = matrix[0][0] * matrix[1][1] - matrix[0][1] * matrix[1][0]
        if det <= 0:
            raise ValueError("信息矩阵非正定")
        g = 0.5 * math.log(det)
        return GainResult(
            g_nats=g,
            status=KNOWN,
            dimension=2,
            reason="二维距离—距离率局部高斯信息增益",
            area_ratio=math.exp(-g),
        )
    except (ValueError, ZeroDivisionError) as exc:
        return GainResult(g_nats=None, status=UNKNOWN, dimension=2, reason=str(exc))
