"""One local workspace with separate online and offline sources."""
from urllib.parse import parse_qs, urlsplit

from .prices import prices, cutoff
from .service import ResearchService
from common.bridge import require

class Backend(ResearchService):
    """Research and personal state live in the workspace."""
    def __init__(self, root, *, price_provider=None, **kwargs):
        super().__init__(root, **kwargs)
        self.price_provider=price_provider

    def market(self,symbol,start,end,as_of=None):
        require(self.source == 'history', '只有虚构演示提供模拟行情。')
        clock=self.view()['as_of']
        # User-specified dates can narrow, never extend, the workspace's market horizon.
        limit=min(cutoff(clock),cutoff(as_of)) if as_of is not None else cutoff(clock)
        return prices(symbol,start,end,limit,provider=self.price_provider)

    def request(self,path,payload=None):
        """Local dispatch boundary. External input cannot configure an account or choose a file."""
        if payload is not None:
            require(isinstance(payload,dict),'请提交 JSON 对象')
            if path=='/api/user-agent/v1':
                return self.submit(payload)
            if path=='/api/clock':
                return self.advance(payload.get('as_of'))
            raise LookupError(path)
        uri=urlsplit(path)
        args=parse_qs(uri.query,keep_blank_values=True,max_num_fields=8)
        require(all(len(v)==1 for v in args.values()),'查询参数不能重复')
        query={k:v[0] for k,v in args.items()}
        if uri.path=='/state':
            return self.view()
        if uri.path=='/api/prices':
            require({'symbol','start','end'}<=query.keys()<= {'symbol','start','end','as_of'},'请指定证券、起止日期')
            return self.market(**query)
        raise LookupError(path)
