"""HTTPcore's real tracing/parsing over explicit network-stream doubles."""
import json
import socket
import ssl

import httpcore
import httpx


class WireStream:
    def __init__(self, outcome):
        self.outcome=outcome
        self.writes=[]
        self.closed=False
        self.read_done=False

    def start_tls(self,ssl_context,server_hostname=None,timeout=None):
        assert ssl_context.verify_mode != ssl.CERT_NONE
        if self.outcome in ('tls_eof','certificate','ssl_protocol'):
            self.close()
            cause={'tls_eof':ssl.SSLEOFError(8,'PRIVATE_TLS'),
                'certificate':ssl.SSLCertVerificationError(1,'PRIVATE_CERT'),
                'ssl_protocol':ssl.SSLError(1,'PRIVATE_SSL')}[self.outcome]
            raise httpcore.ConnectError(cause) from cause
        return self

    def write(self,buffer,timeout=None):
        if self.outcome=='write_error':
            raise httpcore.WriteError('PRIVATE_WRITE')
        self.writes.append(bytes(buffer))

    def read(self,max_bytes,timeout=None):
        if self.outcome=='read_timeout':
            raise httpcore.ReadTimeout('PRIVATE_READ')
        if self.outcome=='write_error':
            raise httpcore.ReadError('PRIVATE_AFTER_WRITE')
        if self.read_done:return b''
        self.read_done=True
        value=self.outcome
        if callable(value):
            packet=json.loads(b''.join(self.writes).split(b'\r\n\r\n',1)[1])
            value=value(packet)
        body=json.dumps(value,ensure_ascii=False).encode('utf-8')
        return b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body

    def get_extra_info(self,info):return None
    def close(self):self.closed=True


class WireBackend:
    def __init__(self,outcomes,*,on_connect=None):
        self.outcomes=list(outcomes)
        self.connections=[]
        self.streams=[]
        self.on_connect=on_connect

    def connect_tcp(self,host,port,timeout=None,local_address=None,socket_options=None):
        self.connections.append({'timeout':timeout})
        if self.on_connect:self.on_connect(len(self.connections))
        outcome=self.outcomes.pop(0)
        if outcome in ('tcp_error','connect_timeout','dns_permanent'):
            if outcome=='connect_timeout':raise httpcore.ConnectTimeout('PRIVATE_TIMEOUT')
            cause=socket.gaierror(socket.EAI_NONAME,'PRIVATE_DNS') if outcome=='dns_permanent' else ConnectionRefusedError('PRIVATE_REFUSED')
            raise httpcore.ConnectError(cause) from cause
        stream=WireStream(outcome);self.streams.append(stream)
        return stream

    def sleep(self,seconds):raise AssertionError('hidden HTTPcore retries must stay disabled')


def wire_client(outcomes,**kwargs):
    backend=WireBackend(outcomes,**kwargs)
    transport=httpx.HTTPTransport(retries=0)
    transport._pool._network_backend=backend  # Test-only stream boundary; no sockets.
    return httpx.Client(transport=transport),backend


def native_reply(value):
    message={'role':'assistant','content':value.get('content')}
    if value.get('tool_calls'):
        message['tool_calls']=[{'id':c['id'],'type':'function','function':{'name':c['name'],
            'arguments':json.dumps(c['arguments'],ensure_ascii=False)}} for c in value['tool_calls']]
    return {'choices':[{'finish_reason':'tool_calls' if value.get('tool_calls') else 'stop','message':message}]}
