from datetime import datetime, timezone
from typing import Any


PROBES = ("dns", "unified_tcp", "unified_http", "vip_http",
          "ubuntu_ping", "ubuntu_tcp", "ubuntu_http",
          "windows_ping", "windows_tcp", "windows_http")
ERRORS = {"timeout", "refused", "dns", "unreachable", "other", "not_available"}


def validate_record(value: Any, people: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("version") != 1:
        raise ValueError("诊断记录格式不支持")
    if value.get("person_id") not in people or value.get("client_os") not in {"windows", "ubuntu", "macos"}:
        raise ValueError("人员或客户端系统未登记")
    timestamp = datetime.fromisoformat(str(value.get("time", "")).replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("诊断时间需要时区")
    result = {
        "version": 1, "person_id": value["person_id"], "client_os": value["client_os"],
        "time": timestamp.astimezone(timezone.utc).isoformat(),
        "tailscale_state": str(value.get("tailscale_state") or "unknown")[:32], "probes": {},
    }
    probes = value.get("probes")
    if not isinstance(probes, dict):
        raise ValueError("缺少诊断探测结果")
    for name in PROBES:
        probe = probes.get(name)
        if not isinstance(probe, dict):
            continue
        clean = {"ok": probe.get("ok") if isinstance(probe.get("ok"), bool) else None}
        duration = probe.get("ms")
        if isinstance(duration, (float, int)) and not isinstance(duration, bool) and 0 <= duration <= 300_000:
            clean["ms"] = round(duration, 2)
        status = probe.get("status")
        if isinstance(status, int) and 100 <= status <= 599:
            clean["status"] = status
        if probe.get("error") in ERRORS:
            clean["error"] = probe["error"]
        if probe.get("path") in {"direct", "relay", "unknown"}:
            clean["path"] = probe["path"]
        result["probes"][name] = clean
    return result


def assess(record: dict[str, Any]) -> dict[str, str]:
    probes = record["probes"]
    http = probes.get("unified_http", {})
    if record["tailscale_state"] not in {"Running", "unknown", "not_available"}:
        return {"level": "failed", "label": "客户端 Tailscale 未连接", "detail": "检查该电脑的 Tailscale 登录与连接状态。"}
    if http.get("status") in {200, 401}:
        return {"level": "success", "label": "客户端到网关可达", "detail": "HTTP 已有响应；尚未验证个人密钥或模型上游。"}
    if http.get("status"):
        return {"level": "failed", "label": f"网关返回 HTTP {http['status']}", "detail": "请求已到达 HTTP 服务，结合网关记录检查服务、权限和上游。"}
    if probes.get("dns", {}).get("ok") is False and probes.get("vip_http", {}).get("status") in {200, 401}:
        return {"level": "failed", "label": "域名解析环节异常", "detail": "统一域名解析失败，但直接访问 Service IP 有响应；检查 MagicDNS。"}
    if any(probes.get(f"{system}_http", {}).get("status") in {200, 401} for system in ("ubuntu", "windows")):
        return {"level": "failed", "label": "统一入口路径异常", "detail": "同一次采样中工位机直连有响应、统一入口失败；优先检查 Service、路由和访问策略。"}
    if any(probes.get(f"{system}_ping", {}).get("ok") for system in ("ubuntu", "windows")):
        return {"level": "failed", "label": "Tailscale 对端可达，服务访问失败", "detail": "节点探测成功不代表端口可访问；检查防火墙、访问策略及网关监听。"}
    return {"level": "unknown", "label": "尚不能定位", "detail": "可能涉及客户端网络、Tailscale、访问策略或工位机离线；不能只凭超时断定原因。"}
