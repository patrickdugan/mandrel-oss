"""Scope a Goose inference credential to one controller-owned attempt."""

import contextlib
import hmac
import json
import secrets
import socketserver
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

from bridge import NoRedirect
from coordinator import Refused


MODEL = 'gdk06-qwen3'
CONTEXT_LIMIT = 8192
MAX_OUTPUT = 256
MAX_REQUEST_BYTES = 65536


class LocalModel:
    """Tokenize first, then submit the very same IDs with a generation ceiling."""

    def __init__(self, base):
        url = urlsplit(base)
        if (url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port
                or url.username or url.password or url.path not in ('', '/')
                or url.query or url.fragment):
            raise ValueError('loopback model endpoint required')
        self.base = base.rstrip('/')
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def post(self, path, body):
        request = urllib.request.Request(
            self.base + path, json.dumps(body).encode(), {'Content-Type': 'application/json'},
        )
        with self.opener.open(request, timeout=40) as response:
            raw = response.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise ValueError('oversized model response')
        return json.loads(raw)

    def prepare(self, messages):
        prompt = self.post('/apply-template', {
            'messages': messages, 'chat_template_kwargs': {'enable_thinking': False},
        })['prompt']
        # Qwen3's template leaves thinking open by default. Keep the same
        # no-thinking prefix even when /apply-template ignores the template option.
        if prompt.endswith('<think>\n'):
            prompt += '\n</think>\n\n'
        tokens = self.post('/tokenize', {'content': prompt, 'add_special': True})['tokens']
        if not tokens or any(type(token) is not int or token < 0 for token in tokens):
            raise ValueError('invalid tokenizer response')
        return tokens

    def complete(self, tokens, output_limit):
        return self.post('/completion', {
            'prompt': tokens, 'cache_prompt': False, 'n_predict': output_limit,
            'stream': False, 'temperature': 0, 'seed': 1,
        })


@contextlib.contextmanager
def worker_broker(attempt, model, socket_path, ttl=90):
    """Serve one expiring model credential, with no Mandrel or publishing routes."""
    if not 1 <= ttl <= 120:
        raise ValueError('invalid broker credential lifetime')
    secret = secrets.token_hex(32)
    deadline = time.monotonic() + ttl
    observations = []

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(50)
            super().setup()

        def log_message(self, *_):
            pass

        def reply(self, status, body):
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def reply_stream(self, response):
            # Completion is already settled before any bytes reach the worker.
            choice = response['choices'][0]
            chunk = {key: response[key] for key in ('id', 'model', 'created')}
            chunk['object'] = 'chat.completion.chunk'
            events = [
                {**chunk, 'choices': [{'index': 0, 'delta': choice['message'], 'finish_reason': None}]},
                {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': choice['finish_reason']}]},
                {**chunk, 'choices': [], 'usage': response['usage']},
            ]
            raw = b''.join(b'data: ' + json.dumps(event).encode() + b'\n\n' for event in events)
            raw += b'data: [DONE]\n\n'
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            if time.monotonic() >= deadline or not hmac.compare_digest(
                self.headers.get('Authorization', '').encode(), ('Bearer ' + secret).encode(),
            ):
                self.reply(401, {'error': {'message': 'credential refused'}})
                return
            if self.path != '/v1/chat/completions':
                self.reply(404, {'error': {'message': 'route unavailable'}})
                return
            try:
                response, streaming = self.complete()
            except (ValueError, TypeError, KeyError):
                observations.append({'failure': 'invalid-contract'})
                self.reply(400, {'error': {'message': 'invalid inference request or receipt'}})
                return
            except (OSError, Refused):
                observations.append({'failure': 'inference-refused-or-uncertain'})
                self.reply(503, {'error': {'message': 'inference refused or uncertain'}})
                return
            if streaming:
                self.reply_stream(response)
            else:
                self.reply(200, response)

        def complete(self):
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_REQUEST_BYTES:
                raise ValueError('invalid request size')
            request = json.loads(self.rfile.read(length))
            if request['model'] != MODEL:
                raise ValueError('text-only model required')
            # Goose advertises its built-in skill loader even with --no-profile.
            # There are no mounted skills, and the broker never forwards tools or
            # emits a tool call. Reject any other declared tool up front.
            if any(tool['function']['name'] != 'load_skill' for tool in request.get('tools', [])):
                raise ValueError('unexpected worker tools')
            messages = request['messages']
            if not isinstance(messages, list) or not messages or any(
                item['role'] not in ('system', 'user', 'assistant') or not isinstance(item['content'], str)
                for item in messages
            ):
                raise ValueError('invalid messages')
            tokens = model.prepare(messages)
            remaining = attempt.c.recovery(attempt.scope, attempt.token)['remaining']
            limit = min(MAX_OUTPUT, remaining - len(tokens), CONTEXT_LIMIT - len(tokens) - 1)
            if limit < 1 or time.monotonic() >= deadline:
                raise Refused('budget or credential exhausted')
            call_id = secrets.token_hex(16)

            def generate(_reserved):
                result = model.complete(tokens, limit)
                prompt = result['tokens_evaluated']
                completion = result['tokens_predicted']
                if type(prompt) is not int or type(completion) is not int or min(prompt, completion) < 0:
                    raise ValueError('unmeasured inference')
                return result, prompt + completion

            result = attempt.invoke(call_id, len(tokens) + limit, generate)
            prompt, completion = result['tokens_evaluated'], result['tokens_predicted']
            observation = {'prompt': prompt, 'completion': completion, 'reserved': len(tokens) + limit}
            observations.append(observation)
            if prompt != len(tokens) or completion > limit or result['truncated']:
                observation['failure'] = 'token-boundary-mismatch'
                raise ValueError('model usage mismatches request')
            content = result['content']
            if not isinstance(content, str):
                raise ValueError('invalid model completion')
            return {
                'id': 'chatcmpl-' + call_id, 'object': 'chat.completion',
                'created': int(time.time()), 'model': MODEL,
                'choices': [{
                    'index': 0, 'message': {'role': 'assistant', 'content': content},
                    'finish_reason': 'length' if result['stop_type'] == 'limit' else 'stop',
                }],
                'usage': {'prompt_tokens': prompt, 'completion_tokens': completion,
                          'total_tokens': prompt + completion},
            }, request.get('stream') is True

    socket_path = socket_path.resolve()
    with socketserver.UnixStreamServer(str(socket_path), Handler) as server:
        # Docker rootless maps the worker UID separately. The containing
        # directory is private and the only mounted path is the socket itself.
        socket_path.chmod(0o666)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield secret, observations
        finally:
            server.shutdown()
            thread.join()
            socket_path.unlink()
