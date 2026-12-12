"""Read-only query primitives; authorization remains with each owning service."""
import re
from datetime import date,datetime,time,timedelta,timezone
from .service import Error


def unpaged(filters):return {k:v for k,v in (filters or {}).items() if k not in ('limit','offset')}


def page_window(filters, default=50, maximum=100):
    def number(name,fallback,cap,minimum=0):
        raw=filters.get(name,fallback)
        if not re.fullmatch(r'[0-9]{1,8}',str(raw)):raise Error('Thông số phân trang không hợp lệ',400)
        value=int(raw)
        if not minimum<=value<=cap:raise Error('Thông số phân trang ngoài giới hạn',400)
        return value
    return number('limit', default or 50, maximum, 1), number('offset', 0, 10000000)


def page_rows(rows,filters=None,default=None,maximum=100):
    filters=filters or {};total=len(rows)
    if default is None and not any(k in filters for k in ('limit','offset')):
        return {'rows':rows,'total':total,'limit':None,'offset':0,'next_offset':None}
    limit,offset = page_window(filters, default, maximum)
    return {'rows':rows[offset:offset+limit],'total':total,'limit':limit,'offset':offset,'next_offset':offset+limit if offset+limit<total else None}


def valid_date(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def calendar_range(filters,start,end):
    values=[]
    for key in (start,end):
        value=filters.get(key)
        if value and not valid_date(value):
            raise Error('Ngày lọc cần dạng YYYY-MM-DD: '+key,400)
        values.append(value or None)
    if all(values) and values[0]>values[1]:raise Error('Ngày bắt đầu phải trước hoặc bằng ngày kết thúc',400)
    return tuple(values)


def in_calendar_range(value,bounds):
    start,end=bounds
    return (not start and not end) or bool(value and (not start or value>=start) and (not end or value<=end))


def vietnam_day_bounds(filters,start='day_from',end='day_to'):
    first,last=calendar_range(filters,start,end);zone=timezone(timedelta(hours=7))
    def instant(value,add=0):
        if not value:return None
        try:
            return datetime.combine(date.fromisoformat(value)+timedelta(days=add),time.min,zone).astimezone(timezone.utc).isoformat()
        except OverflowError:
            raise Error('Ngày lọc ngoài phạm vi được hỗ trợ: '+value,400) from None
    return instant(first),instant(last,1)


def utc_microseconds(value):
    """Exact ISO instant key; timezone-less legacy audit timestamps retain UTC meaning."""
    if not isinstance(value,str):return None
    try:
        instant=datetime.fromisoformat(value)
        if instant.tzinfo is None:instant=instant.replace(tzinfo=timezone.utc)
        delta=instant.astimezone(timezone.utc)-datetime(1970,1,1,tzinfo=timezone.utc)
    except (ValueError,OverflowError):return None
    return (delta.days*86400+delta.seconds)*1000000+delta.microseconds
