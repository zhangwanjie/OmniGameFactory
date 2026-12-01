"""Loopback UI gateway; reuses the image lab queue, never runs a Worker."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT.parents[1]/'backend'))
from app.prototype.workspace_archive import FlowArchive, write_json, file_sha
GET_ROUTES = (
    r'/api/workspace/flows/current',
    r'/api/(trials|actions|batches|batch-selection|lab-leaderboard|agent-animations|workspace-activity)',
    r'/agent-animation-media/agentanim_[0-9a-f]{32}/[^?#]+',
    r'/api/trials/trial_[0-9a-f]{32}/action-options',
    r'/(media|reference-media|action-media|batch-media|lab-build|lab-play)/[^?#]+',
    r'/assets/generated/lab/[^?#]+',
)
POST_ROUTES = (
    r'/api/workspace/flows(?:/flow_[0-9a-f]{32})?',
    r'/api/(trials|batches|lab-leaderboard|agent-animations)',
    r'/api/agent-animations/agentanim_[0-9a-f]{32}/(tester|planner|artist|architect)/review',
    r'/api/trials/trial_[0-9a-f]{32}/actions',
    r'/api/batches/batch_[0-9a-f]{32}/assemble',
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Handler(BaseHTTPRequestHandler):
    def send(self, status, data, content_type='application/json', *, cache_control='no-store'):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', cache_control)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, message):
        self.send(status, json.dumps({'error': message}, ensure_ascii=False).encode())

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)

    def handle_request(self, post):
        host = self.headers.get('Host', '')
        if host not in {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}:
            return self.error(403, 'Loopback only')
        path = urllib.parse.urlsplit(self.path).path
        if not post and path=='/api/agent-animations':
            return self.send(200,(ROOT/'assets/agent_animation_catalog.json').read_bytes())
        if post:
            if self.headers.get('X-Image-Lab') != '1' or self.headers.get('Origin', 'http://'+host) != 'http://'+host:
                return self.error(403, 'Same-origin request required')
        else:
            name = 'index.html' if path == '/' else path.lstrip('/')
            permitted = name in {'workspace.css', 'workspace.js', 'workspace-flow.js', 'lab.js', 'batches.js', 'agent-animations.js'} or bool(re.fullmatch(r'assets/(agent_suffix_v1\.png|agent_wordmark_(planner|artist|architect|tester)_v[12]\.png|agent_idle_manifest\.json|agent_(planner|artist|architect|tester)_idle_v1\.png|office_scene\.jpg|office_workstations\.jpg|agent_(planner|artist|architect|tester)\.png)', name))
            permitted=permitted or name=='assets/agent_work_motion_manifest.json' or bool(re.fullmatch(r'assets/agent-work-motion/[a-z0-9_-]+/(sheet\.png|animation\.json)',name))
            permitted=permitted or name=='meeting-player.js' or bool(re.fullmatch(r'assets/meeting/v[1234]/(sheet\.(png|webp)|animation\.json)',name))
            permitted=permitted or name in {'assets/agent_animation_catalog.json','assets/office_workstations.png'} or bool(re.fullmatch(r'assets/public-agents/(planner|artist|architect|tester)/sheet\.png',name))
            if name == 'index.html' or permitted:
                file = ROOT/name
                if not file.is_file():
                    return self.error(404, 'UI file missing')
                return self.send(200, file.read_bytes(), (mimetypes.guess_type(str(file))[0] or 'application/octet-stream') + ('; charset=utf-8' if file.suffix in {'.html', '.css', '.js'} else ''), cache_control='private, max-age=31536000, immutable' if (re.fullmatch(r'assets/(agent_suffix_v1\.png|agent_wordmark_(planner|artist|architect|tester)_v2\.png)', name) or re.fullmatch(r'assets/meeting/v[1234]/(sheet\.(png|webp)|animation\.json)',name)) else 'no-store')
        recorder=getattr(self.server,'recorder',None)
        if not post and recorder is not None:
            if path=='/api/workspace/flows/archives':
                try:return self.send(200,json.dumps(recorder.listing(),ensure_ascii=False).encode())
                except (OSError,ValueError) as error:return self.error(409,str(error))
            match=re.fullmatch(r'/api/workspace/flows/(flow_[0-9a-f]{32})/archive',path)
            if match:
                try:
                    package=recorder.export(match.group(1))
                    self.send_response(200);self.send_header('Content-Type','application/zip')
                    self.send_header('Content-Length',str(package.stat().st_size))
                    self.send_header('Content-Disposition','attachment; filename="'+match.group(1)+'-reproduction.zip"')
                    self.send_header('Cache-Control','no-store');self.end_headers()
                    with package.open('rb') as stream:
                        while block:=stream.read(256*1024):self.wfile.write(block)
                    return
                except (BrokenPipeError,ConnectionResetError):return
                except (OSError,ValueError) as error:return self.error(409,str(error))
        request_record=None
        routes = POST_ROUTES if post else GET_ROUTES
        if not any(re.fullmatch(pattern, path) for pattern in routes):
            return self.error(404, 'Unknown workspace route')
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 <= size <= 20000:
                return self.error(413, 'Request too large')
            data = self.rfile.read(size) if post else None
            if post and path.startswith('/api/workspace/flows') and recorder is not None:
                try:request_record=recorder.begin_request(path,data)
                except Exception as error:recorder.failure(error)
            upstream = 'http://127.0.0.1:18073'
            headers = {'Content-Type': 'application/json', 'X-Image-Lab': '1', 'Origin': upstream}
            req = urllib.request.Request(upstream+self.path, data=data, headers=headers, method='POST' if post else 'GET')
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(req, timeout=30) as response:
                if request_record is not None:
                    body=response.read()
                    try:recorder.finish_request(request_record,response.status,body)
                    except Exception as error:recorder.failure(error)
                    return self.send(response.status,body)
                # Backend validates registered artifact paths/SHA; do not invent media URLs.
                self.send_response(response.status)
                self.send_header('Content-Type', response.headers.get('Content-Type', 'application/octet-stream'))
                if response.headers.get('Content-Length'):
                    self.send_header('Content-Length', response.headers['Content-Length'])
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                while block := response.read(256*1024):
                    self.wfile.write(block)
        except urllib.error.HTTPError as error:
            body=error.read()
            if request_record is not None:
                try:recorder.finish_request(request_record,error.code,body)
                except Exception as record_error:recorder.failure(record_error)
            self.send(error.code, body, error.headers.get('Content-Type', 'application/json'))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, ValueError) as error:
            self.error(502, '测试页后台连接失败：'+str(error))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18074)
    args = parser.parse_args()
    print(f'OGF Agent Workspace http://127.0.0.1:{args.port}/ -> existing 18073 queue; no Worker', flush=True)
    server=ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    server.recorder=FlowArchive(ROOT.parents[1])
    import os
    write_json(server.recorder.root/'RECORDER_STARTUP.json',{'pid':os.getpid(),'cwd':str(Path.cwd()),'server_source':str(Path(__file__).resolve()),'server_sha256':file_sha(Path(__file__)),'recorder_source':str(ROOT.parents[1]/'backend/app/prototype/workspace_archive.py'),'recorder_sha256':file_sha(ROOT.parents[1]/'backend/app/prototype/workspace_archive.py'),'queue':str(server.recorder.queue),'archive_root':str(server.recorder.root),'model_io':False})
    def record_loop():
        try:server.recorder.run()
        except Exception as error:server.recorder.failure(error)
    threading.Thread(target=record_loop,daemon=True,name='flow-evidence-recorder').start()
    try:server.serve_forever()
    finally:server.recorder.stop.set();server.server_close()
