"""Conservative redaction of common credentials; not a general PII detector."""
import re
from urllib.parse import urlsplit, urlunsplit, unquote, unquote_plus

SENSITIVE = frozenset('password passwd pwd pass secret token accesstoken refreshtoken idtoken authtoken session sessionid sid auth authorization bearer credential credentials key apikey accesskey privatekey clientsecret code oauthcode state nonce signature sig email mail username user login identifier userid account accountid otp pin ticket sso samlresponse samlrequest assertion jwt csrf csrftoken xsrf xsrftoken reset resetpassword recovery magiclink invitation invite verify verification confirmation'.split())
EMAIL = re.compile(r'(?i)\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,63}\b')
TOKEN = re.compile(r'(?i)(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|AKIA[A-Z0-9]{16})')
OPAQUE = re.compile(r'(?=[A-Za-z0-9_-]{32,}(?:$|[^A-Za-z0-9_-]))(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{32,}')
ASSIGN = re.compile(r'(?i)\b(?:password|passwd|token|secret|api[-_ ]?key|authorization|session[-_ ]?id)\s*[:=]\s*[^\s&;]+')

def decoded(value):
    for _ in range(3):
        new=unquote_plus(value)
        if new==value: break
        value=new
    return value

def sensitive_key(key):
    key=re.sub(r'[^a-z0-9]','',decoded(key).casefold())
    return key in SENSITIVE or any(key.endswith(s) for s in ('token','password','secret','sessionid','apikey','signature','credential')) or key.startswith(('xamz','xgoog','oauth','saml'))

def sensitive_value(value):
    value=decoded(value)
    return bool(EMAIL.search(value) or TOKEN.search(value) or OPAQUE.search(value) or ASSIGN.search(value) or re.search(r'(?i)\bBearer\s+\S+',value))

def query_filter(query):
    def safe(part):
        if not part or sensitive_key(part.partition('=')[0]) or sensitive_value(part): return False
        # Encoded redirect and nested query parameters can also carry credentials.
        for nested in re.split(r'[?&#;]',decoded(part))[1:]:
            if '=' in nested and sensitive_key(nested.partition('=')[0]): return False
        return True
    return '&'.join(part for part in query.split('&') if safe(part))

def filter_url(raw, *, full):
    u=urlsplit(raw)
    # Path components after known credential markers are not retained, even in path mode.
    parts=u.path.split('/')
    cleaned=[]; secret_next=False
    for part in parts:
        value=decoded(part)
        if secret_next or sensitive_value(value) or any(sensitive_key(p.partition('=')[0]) for p in value.split(';')[1:]):
            cleaned.append('[masque]')
        else: cleaned.append(part)
        secret_next=bool(part and sensitive_key(part))
    path='/'.join(cleaned) or '/'
    if not full: return urlunsplit((u.scheme,u.netloc,path,'',''))
    query=query_filter(u.query)
    fragment=u.fragment
    # Keep ordinary anchors, not fragment parameters or sensitive fragments.
    if '=' in decoded(fragment) or '?' in decoded(fragment) or sensitive_value(fragment): fragment=''
    return urlunsplit((u.scheme,u.netloc,path,query,fragment))

def filter_title(value):
    if sensitive_value(value):
        return ''
    return value


def changed_for_privacy(raw):
    original=urlsplit(raw); filtered=urlsplit(filter_url(raw,full=True))
    return (original.path or '/',original.query,original.fragment)!=(filtered.path,filtered.query,filtered.fragment)
