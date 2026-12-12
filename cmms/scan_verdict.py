"""Server-owned, bounded scan proofs. A heartbeat is health, not a verdict expiry."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import time

SIGNATURE_MAX_AGE = 72 * 3600  # Defender and other scanners using the default policy.
# The stored identifier names the proof format.
PROOF_POLICY = 'original-sha256-signature-72h-v1'
LEGACY_WINDOWS_POLICY = 'original-sha256-signature-72h-v1'
CONTEXT_KEY = 'scanner_context_v1'


def scan_context(value, now=None, *, max_signature_age=SIGNATURE_MAX_AGE):
    if not isinstance(value, dict):raise ValueError('SCAN_CONTEXT_REQUIRED')
    now=time.time() if now is None else now
    result={}
    for key in ('engine_version','signature_version'):
        part=value.get(key)
        if not isinstance(part,str) or len(part)>40 or not re.fullmatch(r'\d+(?:\.\d+){0,3}',part):raise ValueError('SCAN_VERSION_INVALID')
        result[key]=part
    for key in ('checked_at','signature_updated_at'):
        stamp=datetime.fromisoformat(value[key])
        if stamp.tzinfo is None:raise ValueError('SCAN_TIMEZONE_REQUIRED')
        age=now-stamp.timestamp()
        if age < -60:raise ValueError('SCAN_CONTEXT_EXPIRED')
        if key=='signature_updated_at' and max_signature_age is not None and age>max_signature_age:
            raise ValueError('SCAN_CONTEXT_EXPIRED')
        result[key]=stamp.astimezone(timezone.utc).isoformat()
    checked=datetime.fromisoformat(result['checked_at']).timestamp()
    signature=datetime.fromisoformat(result['signature_updated_at']).timestamp()
    if signature>checked+60:raise ValueError('SCAN_SIGNATURE_POSTDATES_CHECK')
    if value.get('service_enabled') is not True or value.get('antivirus_enabled') is not True:raise ValueError('SCAN_NOT_ENABLED')
    return {**result,'service_enabled':True,'antivirus_enabled':True}


class AttestedScanner:
    """Only trusted scanner implementations use this interface; never HTTP input."""
    context_recorder=None
    max_signature_age=SIGNATURE_MAX_AGE

    def validate_context(self,proof):
        return scan_context(proof,max_signature_age=self.max_signature_age)

    @property
    def context_binding(self):return self.tag

    def record_context(self,proof):
        if self.context_recorder:self.context_recorder(self.validate_context(proof))

    def seal_context(self,proof,tenant):
        value={'policy':PROOF_POLICY,'tenant':tenant,'scanner':self.tag,'binding':self.context_binding,'evidence':self.validate_context(proof)}
        raw=json.dumps(value,sort_keys=True,separators=(',',':'))
        key=getattr(self,'key',None)
        value['mac']=hmac.new(key.encode('ascii'),raw.encode(),hashlib.sha256).hexdigest() if key else None
        return json.dumps(value,sort_keys=True,separators=(',',':'))

    def open_context(self,encoded,tenant):
        try:
            value=json.loads(encoded)
            if not isinstance(value,dict) or set(value)!={'policy','tenant','scanner','binding','evidence','mac'}:return None
            mac=value.pop('mac');key=getattr(self,'key',None)
            raw=json.dumps(value,sort_keys=True,separators=(',',':'))
            if key:
                expected=hmac.new(key.encode('ascii'),raw.encode(),hashlib.sha256).hexdigest()
                if not isinstance(mac,str) or not hmac.compare_digest(mac,expected):return None
            elif mac is not None:return None
            if (value['policy'],value['tenant'],value['scanner'],value['binding'])!=(PROOF_POLICY,tenant,self.tag,self.context_binding):return None
            return self.validate_context(value['evidence'])
        except (ValueError,TypeError,KeyError,OverflowError):return None

    def verifies_original(self,proof,sha256,size,context=None):
        try:
            context=self.validate_context(context if context is not None else self.current_evidence)
            # Compatibility only for proofs whose enabled flags the old bridge validated but omitted.
            recorded=self.validate_context({'service_enabled':True,'antivirus_enabled':True,**proof} if self.tag=='defender-outbound-v1' else proof)
            policy=proof.get('policy',LEGACY_WINDOWS_POLICY if self.tag=='defender-outbound-v1' else None)
            return (policy==PROOF_POLICY and proof.get('scanner')==self.tag and proof.get('sha256')==sha256
                and type(size) is int and size>0 and type(proof.get('bytes')) is int and proof['bytes']==size
                and type(proof.get('exit_code')) is int and proof['exit_code']==0 and proof.get('unchanged') is True
                and isinstance(proof.get('job_id'),str) and bool(re.fullmatch('[0-9a-f]{64}',proof['job_id']))
                and all(recorded[k]==context[k] for k in ('engine_version','signature_version')))
        except (ValueError,TypeError,KeyError,OverflowError):return False
