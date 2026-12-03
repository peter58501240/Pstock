"""A-class breakout/retest strategy, based only on completed bars."""
import statistics

from trade_quality import atr14, avg

LOOKBACK = 20


def volume_ratio(bars, i):
    return bars[i][5] / max(avg([b[5] for b in bars[i-20:i]]), 1)


def bollinger_position(bars, i, price):
    closes = [b[4] for b in bars[i-19:i+1]]
    half_band = 2 * statistics.pstdev(closes)
    return 10 * (price - avg(closes)) / half_band if half_band > 0 else None


def scan_retest(bars):
    """Latest prior breakout owns the setup; once confirmed it cannot re-fire."""
    end = len(bars) - 1
    if end < 33:
        return {"retest_state": "none"}

    # Use the same threshold as today's existing 10-day breakout trigger.
    for i in range(end - 1, max(22, end - LOOKBACK - 1), -1):
        _, _, _, _, close, _ = bars[i]
        level = max(b[2] for b in bars[i-10:i])
        if close <= max(level, bars[i-1][4]) or volume_ratio(bars, i) < 1.1:
            continue
        if close <= avg([b[4] for b in bars[i-19:i+1]]):
            continue
        volatility = atr14(bars[:i+1])
        if not volatility:
            continue

        floor = level - 0.5 * volatility
        touched = False
        pullback_volumes = []
        positions = []
        details = {
            "breakout_date": bars[i][0],
            "breakout_level": round(level, 3),
            "retest_floor": round(floor, 3),
            "retest_days": end - i,
        }
        def touch_details():
            return {
                "retest_low_position": round(min(positions), 3) if positions else None,
                "retest_at_or_below_5": bool(positions and min(positions) <= 5),
                "retest_min_volume_ratio": round(min(pullback_volumes), 3) if pullback_volumes else None,
            }

        for j in range(i + 1, end + 1):
            _, opened, _, low, close, _ = bars[j]
            if close < floor or low < level - volatility:
                return {**details, **touch_details(), "retest_state": "invalid"}
            tagged = low <= level + 0.35 * volatility
            if tagged:
                touched = True
            # Record volume only on sessions which test the zone.
            if tagged:
                vr = volume_ratio(bars, j)
                if vr > 0:
                    pullback_volumes.append(vr)
                position = bollinger_position(bars, j, low)
                if position is not None:
                    positions.append(position)
            contracted = any(0 < v < 1 for v in pullback_volumes)
            if touched and contracted and close >= level and close > max(opened, bars[j-1][4]):
                pos = bollinger_position(bars, j, close)
                return {
                    **details,
                    **touch_details(),
                    "retest_state": "confirmed" if j == end else "already_confirmed",
                    "retest_close_position": round(pos, 3) if pos is not None else None,
                }
        return {**details, **touch_details(), "retest_state": "pulling_back" if touched else "awaiting_retest"}
    return {"retest_state": "none"}


def apply_staged_retest(quality, bars, group):
    if group != "A":
        return quality
    result = {**quality, **scan_retest(bars)}
    state = result["retest_state"]
    if quality.get("entry_type") == "突破確認":
        return result
    stage = {
        "confirmed": "量縮回踩止跌",
        "pulling_back": "回踩中",
        "awaiting_retest": "等待回踩",
        "invalid": "回踩失敗",
        "already_confirmed": "回踩已確認過",
    }.get(state, "尚未形成可執行型態")
    result.update(entry_type=stage, entry_confirmed_at_close=state == "confirmed")
    if quality.get("quality_status") != "avoid":
        status = "watch" if state == "confirmed" else "wait"
        result.update(quality_status=status, entry_quality=status,
                      quality_state="隔日關注，非直接買進" if status == "watch" else stage)
    return result
