import sys
sys.path.insert(0, r"apps/api")
from app.modules.finance_os.platform_ai_runtime.loop.native_loop import (
    ScriptedModel,
    _last_user,
    _scripted_follow_up,
    run_native_loop,
)
from app.modules.finance_os.platform_ai_runtime.loop.semantic import SandboxStore

class Tracing(ScriptedModel):
    def converse(self, messages, tools, *, tier="strong"):
        user = _last_user(messages)
        print("TURN", self.calls, "USER_HAS", "118000" in user.lower(), "TOOL", any(str(m.get("content","")).startswith("Tool result") for m in messages))
        print("FOLLOW", _scripted_follow_up(user, messages))
        return super().converse(messages, tools, tier=tier)

run_native_loop(
    "Create a bill from Acme Traders for 118000 including 18% GST dated 1 Dec",
    org_id="11111111-1111-4111-8111-111111111111",
    model=Tracing(),
    sandbox=SandboxStore(),
)
