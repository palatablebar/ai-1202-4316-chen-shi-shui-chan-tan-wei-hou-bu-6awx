"""同摊邀约的时段排布。

批量出邀约时，同一摊位上的每一单都必须：

* 落在摊位对外经营窗口内，并在两端留出清洗/交接余量；
* 至少排够摊位登记的最短租时 ``min_hours``；
* 与批前已占预约及本批已排邀约之间保留 ``clean_buffer`` 清场时间。

时间窗口一律左闭右开，与检索侧的半开区间约定保持一致。
"""

from collections.abc import Mapping, Sequence

from ..mutual_offer.contracts import VendorProfile


def buffer_seconds(stall: Mapping, market_buffer: int) -> int:
    """清场余量取摊位登记值与商贩自报值的较大者（分钟 -> 秒）。"""
    clean = int(stall['fields']['clean_buffer'])
    return 60 * max(clean, int(market_buffer))


def minimum_seconds(stall: Mapping) -> int:
    return int(stall['fields']['min_hours']) * 3600


def _seller_field(seller, name: str):
    if isinstance(seller, Mapping):
        return seller[name]
    return getattr(seller, name)


def earliest_turn(stall: Mapping, seller: VendorProfile | Mapping,
                  bookings: Sequence[tuple[int, int]]) -> tuple[int, int] | None:
    """返回在既有 ``bookings`` 之后最早可排的 ``(start, end)``。

    ``bookings`` 是同一摊位上已承诺的原始占用区间（批前预约或本批已排
    邀约）。找不到满足最短租时与清场间隔的区间时返回 ``None``，由调用方
    改派其他摊位或留空。
    """
    market_buffer = _seller_field(seller, 'market_buffer')
    start_wanted = _seller_field(seller, 'start')
    end_wanted = _seller_field(seller, 'end')

    margin = buffer_seconds(stall, market_buffer)
    needed = minimum_seconds(stall)
    first = max(int(start_wanted), int(stall['opens']) + margin)
    last = min(int(end_wanted), int(stall['closes']) - margin)
    for booked_open, booked_close in sorted(bookings, key=lambda interval: (interval[0], interval[1])):
        if first + needed <= int(booked_open) - margin:
            break
        if int(booked_close) + margin > first:
            first = int(booked_close) + margin
    if first + needed <= last:
        return first, first + needed
    return None


def booking_from_reservation(reservation: Mapping) -> tuple[int, int, str]:
    return int(reservation['opens']), int(reservation['closes']), str(reservation.get('request', ''))
