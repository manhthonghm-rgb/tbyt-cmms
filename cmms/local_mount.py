"""Mount an isolated existing synthetic DB without sharing sessions or scanner."""
from urllib.parse import urlparse

def mounted_handler(main_handler,test_handler,mount='/kiem-thu'):
    class Handler(main_handler):
        def dispatch(self,method):
            path=urlparse(self.path).path
            if path==mount:
                if method=='GET':return self.send(b'',302,headers={'Location':mount+'/'})
                return self.send({'error':'Dùng đường dẫn kiểm thử đầy đủ'},404)
            if path.startswith(mount+'/'):
                # A per-request delegate keeps each handler's DB/session closures.
                delegate=object.__new__(test_handler)
                delegate.__dict__=self.__dict__.copy()
                delegate.__dict__.pop('_headers_buffer',None)
                delegate.path=self.path[len(mount):]
                getattr(test_handler,'do_'+method)(delegate)
                self.close_connection=delegate.close_connection
            else:getattr(main_handler,'do_'+method)(self)
        def do_GET(self):self.dispatch('GET')
        def do_POST(self):self.dispatch('POST')
    return Handler
