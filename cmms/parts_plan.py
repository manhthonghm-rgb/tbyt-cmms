"""Calendar replacement demand and purchase preview for one shared source pool."""
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta


NEED_SAMPLE_SIZE = 8
TRACE_PAGE_SIZE = 50


class _SampledNeeds:
    def __init__(self):
        self.count = 0
        self.entries = []

    def __len__(self):
        return self.count

    def __getitem__(self, window):
        return self.entries[window]

    def append(self, entry):
        self.entries.append(entry)
        self.count += 1


def calendar_due(previous, months):
    year, month = divmod(previous.year * 12 + previous.month - 1 + months, 12)
    if year > date.max.year:
        return None
    month += 1
    return date(year, month, min(previous.day, monthrange(year, month)[1]))


def _schedule(anchor, months, end, today):
    due = calendar_due(date.fromisoformat(anchor), months)
    sequence = 1
    while due is not None and due <= end:
        needed = max(due, today)
        if needed <= end:
            yield sequence, needed, due.isoformat()
            sequence += 1
        # An overdue open replacement has no verified next installation date.
        if due < today:
            break
        due = calendar_due(due, months)


def _need(position, sequence, original_due_on):
    return {
        'id': f"{position['id']}:{position['basis_revision']}:{position['revision']}:{sequence}",
        'device_id': position['device_id'],
        'device_code': position['device_code'],
        'position': position['position'],
        'original_due_on': original_due_on,
        'depends_on_prior_replacement': sequence > 1,
    }


def demand(positions, end, today, *, sampled=False):
    by_day = defaultdict(_SampledNeeds if sampled else list)
    schedules = {}
    omitted = {}
    for position in positions:
        anchor, months = schedule = (position['last_on'], position['cycle_months'])
        if schedule in omitted:
            omitted[schedule] += 1
            continue
        if schedule not in schedules:
            schedules[schedule] = list(_schedule(anchor, months, end, today))
        keep_sampling = not sampled
        for sequence, needed, original_due_on in schedules[schedule]:
            entries = by_day[needed]
            if sampled and len(entries) >= NEED_SAMPLE_SIZE:
                entries.count += 1
                continue
            keep_sampling = True
            entries.append(_need(position, sequence, original_due_on))
        if not keep_sampling:
            omitted[schedule] = 0
    # Count omitted entries without allocating an item for each occurrence.
    for schedule, count in omitted.items():
        for _, needed, _ in schedules[schedule]:
            by_day[needed].count += count
    return sorted(by_day.items())


def trace_demand(positions, end, today, on, offset):
    if not today <= on <= end:
        return 0, []
    schedules = {}
    page, total = [], 0
    page_end = offset + TRACE_PAGE_SIZE
    for position in positions:
        anchor, months = schedule = (position['last_on'], position['cycle_months'])
        if schedule not in schedules:
            schedules[schedule] = next(((number, original_due)
                                        for number, needed, original_due in _schedule(anchor, months, on, today)
                                        if needed == on), None)
        occurrence = schedules[schedule]
        if occurrence is not None:
            if offset <= total < page_end:
                page.append(_need(position, *occurrence))
            total += 1
    return total, page


def balance(by_day, today, stock, lead_days, pack, minimum, *, start=None):
    """Carry one pool from the cutoff through the period, using each receipt once."""
    start = start or today
    if stock is None:
        return [_line(day, needs, start) for day, needs in by_day]
    arrivals = sorted(stock['arrivals'])
    reserve = stock['reserve']
    if reserve and all(day != start for day, _ in by_day):
        by_day = sorted([*by_day, (start, [])])
    confirmed = planned = stock['available']
    can_order = None not in (lead_days, pack, minimum)
    earliest = today + timedelta(days=lead_days) if can_order else None
    incoming_by_earliest = sum(quantity for day, quantity in arrivals if can_order and day <= earliest)
    received = pending_order = index = 0
    rows = []
    for day, needs in by_day:
        incoming = 0
        while index < len(arrivals) and arrivals[index][0] <= day:
            incoming += arrivals[index][1]
            index += 1
        received += incoming
        receipts = 0
        if pending_order and day >= earliest:
            receipts, pending_order = pending_order, 0
        confirmed += incoming - len(needs)
        planned += incoming + receipts - len(needs)
        target = reserve if day >= start else 0
        shortage = max(0, target - confirmed)
        order = qty = ready = None
        if can_order:
            order = day - timedelta(days=lead_days)
            ready = max(day, earliest)
            if ready > day:
                later_supply = pending_order + incoming_by_earliest - received
            else:
                later_supply = 0
            needed = max(0, target - planned - later_supply)
            qty = (max(needed, minimum) + pack - 1) // pack * pack if needed else 0
            if ready == day:
                planned += qty
            else:
                pending_order += qty
        projected_gap = max(0,target-planned) if can_order else None
        rows.append(_line(day,needs,start,shortage,qty,order,ready,projected_gap))
    return rows


def _line(day, needs, start, shortage=None, qty=None, order=None, ready=None, projected_gap=None):
    return {
        'need_on': day.isoformat(), 'needs': needs, 'quantity': len(needs),
        'before_period': day < start,
        'shortage': shortage, 'suggested_purchase': qty,
        'order_by': order.isoformat() if qty else None,
        'proposed_ready_on': ready.isoformat() if qty else None,
        'projected_gap_on_need': projected_gap,
        'late': bool(projected_gap),
    }
