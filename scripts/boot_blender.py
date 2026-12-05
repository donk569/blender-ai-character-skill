import bpy, sys, os

LOG = os.environ.get("CHARPIPE_BOOT_LOG") or os.path.join(os.path.expanduser("~"), ".charpipe_boot.txt")
def L(*a):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(" ".join(str(x) for x in a) + "\n")

L("boot start")

try:
    bpy.ops.preferences.addon_enable(module="blender_mcp")
    L("addon enabled")
except Exception as e:
    L("addon_enable failed:", e)

# 启动时加载的工程由环境变量给；不设就停在空场景（阶段一脚本自己会清场）
BLEND = os.environ.get("CHARPIPE_BLEND", "")
if BLEND and os.path.exists(BLEND):
    bpy.ops.wm.open_mainfile(filepath=BLEND)
    L("opened", BLEND)
else:
    L("start with empty scene")

mod = sys.modules.get("blender_mcp")
L("module:", mod)
try:
    if not getattr(bpy.types, "blendermcp_server", None):
        bpy.types.blendermcp_server = mod.BlenderMCPServer(port=9876)
    srv = bpy.types.blendermcp_server
    srv.start()
    L("server started, running =", srv.running, "port 9876")
except Exception as e:
    L("server start failed:", repr(e))

L("boot done")
