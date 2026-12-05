"""Blender 桥接：直接通过 9876 端口与 MCP for Blender 插件的 socket 服务通信。
用法:
  python blender_bridge.py scene
  python blender_bridge.py run <py文件路径> ['{"参数":"值"}']
"""
import json
import os
import socket
import sys
import time

HOST, PORT = "127.0.0.1", 9876
BUF = 65536


def send_command(cmd_type, params=None, timeout=600):
    payload = {"type": cmd_type, "params": params or {}}
    s = socket.create_connection((HOST, PORT), timeout=timeout)
    try:
        s.sendall(json.dumps(payload).encode("utf-8"))
        chunks = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            s.settimeout(max(1, deadline - time.time()))
            try:
                chunk = s.recv(BUF)
            except socket.timeout:
                break
            if not chunk:
                break
            chunks.append(chunk)
            data = b"".join(chunks)
            try:
                return json.loads(data.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                if data.endswith(b"}") or data.endswith(b"}\n"):
                    continue
                continue
        raw = b"".join(chunks).decode("utf-8", "replace")
        return {"status": "error", "message": "no valid response", "raw": raw[:2000]}
    finally:
        s.close()


def run_file(path, params=None, timeout=600):
    """执行脚本；params 会作为全局变量 PARAMS 注入到 Blender 侧的命名空间"""
    code = open(path, encoding="utf-8").read()
    # Blender 侧是 exec 执行，没有 __file__；把脚本目录显式注入
    head = "SCRIPTS_DIR = %s\n" % json.dumps(os.path.dirname(os.path.abspath(path)), ensure_ascii=False)
    if params:
        # 用 json.loads 还原：json.dumps 会输出 true/false/null，直接 exec 会 NameError
        head += ("import json as _charpipe_json\n"
                 "PARAMS = _charpipe_json.loads(%r)\n"
                 % json.dumps(params, ensure_ascii=False))
    code = head + code
    return send_command("execute_code", {"code": code}, timeout=timeout)


def brief(res, limit=3000):
    out = json.dumps(res, ensure_ascii=False)
    return out if len(out) <= limit else out[:limit] + f"... (共{len(out)}字符)"


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "scene"
    if mode == "scene":
        print(brief(send_command("get_scene_info")))
    elif mode == "run":
        t0 = time.time()
        params = json.loads(sys.argv[3]) if len(sys.argv) > 3 else None
        res = run_file(sys.argv[2], params)
        print(brief(res))
        print(f"[耗时 {time.time()-t0:.1f}s]")
    else:
        print(brief(send_command(mode, json.loads(sys.argv[2]) if len(sys.argv) > 2 else {})))
