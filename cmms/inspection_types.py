"""User-confirmed type selections for new device records; not legal conclusions."""
DEVICE_TYPES = {
    'Máy X quang thường quy': 'radiation', 'Máy X quang di động': 'radiation',
    'Máy chụp X quang C-arm': 'radiation', 'Hệ thống chụp cắt lớp': 'radiation',
    'Hệ thống chụp mạch': 'radiation', 'Máy X quang răng': 'radiation',
    'Máy X quang vú': 'radiation', 'Máy đo loãng xương X-quang': 'radiation',
    'Máy thở': 'medical', 'Máy gây mê': 'medical', 'Máy gây mê kèm thở': 'medical',
    'Dao mổ điện cao tần': 'medical', 'Lồng ấp trẻ sơ sinh': 'medical',
    'Máy phá rung tim': 'medical', 'Máy thận nhân tạo': 'medical',
    'Huyết áp kế': 'measuring', 'Áp kế': 'measuring', 'Cân đồng hồ trên 100 kg': 'measuring',
    'Cân phân tích': 'measuring', 'Cân đĩa': 'measuring', 'Nhiệt ẩm kế': 'measuring',
    'Nhiệt kế': 'measuring', 'Nhiệt kế y học thủy tinh – thủy ngân có cơ cấu cực đại': 'measuring',
    'Máy điện tim': 'measuring', 'Máy điện não': 'measuring', 'Máy đo khúc xạ': 'measuring',
    'Nồi hấp': 'safety', 'Máy hấp tiệt trùng nhiệt độ cao': 'safety',
    'Bình tích khí nén': 'safety', 'Bình chịu áp lực': 'safety',
    'Chai, bình chứa khí': 'safety', 'Hệ thống đường ống dẫn khí y tế': 'safety',
    'Máy oxy cao áp điều trị': 'safety',
}
