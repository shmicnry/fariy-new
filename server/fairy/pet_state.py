"""Shared mood snapshot for the owner interface and local conversation."""

from datetime import datetime, timezone
import json


def read_pet_state(service, autonomy):
    """Deterministic mood from persisted signals; every state is traceable (缘起)."""
    with service.db.sessions() as session:
        config = autonomy._config(session)
        pending = []
        for row in service.rows(session, "approval"):
            data = json.loads(row.payload)
            expires = data.get("expires_at")
            if (
                data.get("decision") is None
                and expires
                and datetime.fromisoformat(expires) > datetime.now(timezone.utc)
            ):
                pending.append(row)
        goals = autonomy._goal_rows(session)
        active = [g for g in goals if g.status == "active"]
        done_today = [
            g
            for g in goals
            if g.status == "completed"
            and autonomy._is_today(json.loads(g.payload).get("completed_at"))
        ]
        budget = autonomy.budget(session)
    signals = {
        "pending_approvals": len(pending),
        "active_goals": len(active),
        "completed_today": len(done_today),
        "autonomy_enabled": budget["enabled"],
        "remaining_minutes": budget["remaining_minutes"],
    }
    if pending:
        mood, label = "waiting", "等待确认"
        reasons = [f"{len(pending)} 条站内操作正在等待你的确认"]
    elif active:
        mood, label = "busy", "专注工作"
        reasons = [f"{len(active)} 个自主目标进行中"]
    elif done_today:
        mood, label = "fulfilled", "今日有成"
        reasons = [f"今天完成了 {len(done_today)} 个自主目标"]
    elif budget["enabled"] and budget["remaining_minutes"] <= 0:
        mood, label = "resting", "预算休整"
        reasons = ["今日自主预算已用尽，进入休整"]
    else:
        mood, label = "calm", "平静待机"
        reasons = ["没有待确认操作或进行中的目标，处于待机"]
    return {
        "mood": mood,
        "label": label,
        "reasons": reasons,
        "signals": signals,
        "appearance": {
            "skin": config.get("pet_skin", "builtin"),
            "model_url": config.get("pet_model_url", ""),
            "fallback": "builtin",
        },
    }
