"""水域生态治理调度平台 - 业务规则引擎

提供跨模块数据流转、业务规则判定、阈值校验、角色操作准入等核心业务能力。
所有跨模块流程在此统一管理，各领域服务通过此引擎完成联动。
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Any

# 使用延迟导入而非模块级导入，确保测试 reload 后引用最新数据
def _store():
    from app.store import store as _s
    return _s


# 同一举报的转办必须串行：两位经办人同时重试时，检查“是否已有草稿”和建草稿
# 之间不能插入另一次提交，否则会各建一张草稿。
_TRANSFER_LOCK = threading.RLock()

# 举报/督办之间允许继续推进的状态。
_OPEN_ORDER_STATUSES = ("草稿", "待确认")


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _next_id(module: str) -> int:
    rows = _store().rows(module)
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _same_id(left: Any, right: Any) -> bool:
    """种子数据和接口入参的 id 可能是 int/str，统一后比较。"""
    try:
        return int(left) == int(right)
    except (TypeError, ValueError):
        return left == right


# ============================================================
# 业务角色定义
# ============================================================

PERSONA_MODULES = {
    "环保专员": {
        "water_body", "alert_rule", "alert_event", "rectify_order",
        "restore_check", "river_patrol", "wetland", "justice_case", "public_report",
    },
    "检测员": {
        "sample_point", "water_quality", "pollution_src", "discharge_rec", "monitor_stn",
    },
    "治理队长": {
        "rectify_prog", "eco_restore", "algae_ctrl", "sediment",
    },
}


def persona_for_module(module_key: str) -> str | None:
    """返回模块对应的主要角色。"""
    for persona, modules in PERSONA_MODULES.items():
        if module_key in modules:
            return persona
    return None


def modules_for_persona(persona: str) -> set[str]:
    """返回角色可操作的模块集合。"""
    return PERSONA_MODULES.get(persona, set())


# ============================================================
# 预警规则引擎 - 水质超标检测
# ============================================================

def parse_numeric(value: Any) -> float | None:
    """将字符串或数字转为浮点数，转换失败返回 None。"""
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def check_water_quality_threshold(
    water_quality_entry: dict[str, Any],
    alert_rules: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """检测水质记录是否触发预警规则。

    交叉模块流程：水质检测 × 预警规则 → 预警事件
    对每条已确认的预警规则，逐一校验水质指标是否超标。
    返回触发的规则列表（含实际数值）。
    """
    triggered = []
    for rule in alert_rules:
        if rule.get("status") != "已确认":
            continue
        indicator = rule.get("指标名称", "")
        threshold_val = parse_numeric(rule.get("预警阈值"))
        if threshold_val is None:
            continue

        # 根据指标名称匹配水质中的字段
        indicator_map = {
            "pH值": "pH值",
            "溶解氧": "溶解氧",
            "氨氮浓度": "氨氮浓度",
            "藻类密度": "藻类密度",
        }
        field = indicator_map.get(indicator, indicator)
        actual_val = parse_numeric(water_quality_entry.get(field))
        if actual_val is None:
            continue

        # pH值特殊处理：正常范围 6-9，低于6或高于9视为异常
        if indicator == "pH值":
            if actual_val < threshold_val or actual_val > 9.0:
                triggered.append({
                    "rule_id": rule.get("id"),
                    "rule_indicator": indicator,
                    "threshold": threshold_val,
                    "actual_value": actual_val,
                    "trigger_level": rule.get("触发等级", "一般"),
                    "notify_target": rule.get("通知对象", ""),
                })
        elif indicator == "溶解氧":
            # 溶解氧：低于阈值视为异常（越低越差）
            if actual_val < threshold_val:
                triggered.append({
                    "rule_id": rule.get("id"),
                    "rule_indicator": indicator,
                    "threshold": threshold_val,
                    "actual_value": actual_val,
                    "trigger_level": rule.get("触发等级", "一般"),
                    "notify_target": rule.get("通知对象", ""),
                })
        else:
            # 其他指标：超过阈值触发（氨氮等越高越差）
            if actual_val > threshold_val:
                triggered.append({
                    "rule_id": rule.get("id"),
                    "rule_indicator": indicator,
                    "threshold": threshold_val,
                    "actual_value": actual_val,
                    "trigger_level": rule.get("触发等级", "一般"),
                    "notify_target": rule.get("通知对象", ""),
                })
    return triggered


def auto_create_alert_event(
    water_quality_entry: dict[str, Any],
    triggered_rule: dict[str, Any],
) -> dict[str, Any]:
    """根据水质超标自动生成预警事件。

    交叉模块流程：预警规则+水质检测 → 预警事件
    """
    rows = _store().rows("alert_event")
    event_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    event = {
        "id": event_id,
        "status": "草稿",
        "pending": True,
        "abnormal": True,
        "超标指标": triggered_rule["rule_indicator"],
        "实测数值": str(triggered_rule["actual_value"]),
        "所属水域": water_quality_entry.get("所属水域", water_quality_entry.get("水域名称", "未知")),
        "触发时刻": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "登记编号": f"ALER-{event_id:04d}",
        "负责人": water_quality_entry.get("负责人", "系统自动"),
        "生效版本": "v1",
        "备注说明": (
            f"自动触发：{triggered_rule['rule_indicator']}实测"
            f"{triggered_rule['actual_value']}，超出阈值{triggered_rule['threshold']}，"
            f"触发等级{triggered_rule['trigger_level']}"
        ),
    }
    rows.append(event)
    return event


# ============================================================
# 排污溯源 - 排放超标判定
# ============================================================

def check_discharge_exceedance(
    discharge_entry: dict[str, Any],
    exceed_thresholds: dict[str, float] | None = None,
) -> bool:
    """判断排放记录是否超标。

    交叉模块流程：排放记录 → 督办整改
    """
    if exceed_thresholds is None:
        exceed_thresholds = {
            "排放总量": 100.0,
            "浓度均值": 50.0,
            "超标时长": 2.0,
        }
    exceed = False
    for field, threshold in exceed_thresholds.items():
        val = parse_numeric(discharge_entry.get(field))
        if val is not None and val > threshold:
            exceed = True
            break
    return exceed


def auto_create_rectify_order_from_discharge(
    discharge_entry: dict[str, Any],
) -> dict[str, Any] | None:
    """排放超标时自动发起督办整改。

    交叉模块流程：排放记录超标 → 督办整改
    """
    if not check_discharge_exceedance(discharge_entry):
        return None

    rows = _store().rows("rectify_order")
    order_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    order = {
        "id": order_id,
        "status": "草稿",
        "pending": True,
        "abnormal": True,
        "污染问题": f"排放超标：总量{discharge_entry.get('排放总量', 'N/A')}，"
                   f"浓度均值{discharge_entry.get('浓度均值', 'N/A')}",
        "责任单位": discharge_entry.get("责任单位", "待确认"),
        "整改期限": (datetime.now() + timedelta(days=15)).strftime("%Y-%m-%d"),
        "执法依据": "《水污染防治法》第十条",
        "登记编号": f"RECT-{order_id:04d}",
        "负责人": discharge_entry.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"由排放记录{discharge_entry.get('id')}超标自动发起",
        "_source_discharge_id": discharge_entry.get("id"),
    }
    rows.append(order)
    return order


# ============================================================
# 巡河记录 → 排污溯源/执法案件
# ============================================================

def create_pollution_source_from_patrol(
    patrol_entry: dict[str, Any],
) -> dict[str, Any] | None:
    """巡河发现问题时新建排污溯源记录。

    交叉模块流程：巡河记录 → 排污溯源
    """
    finding = patrol_entry.get("发现问题", "")
    if not finding or "正常" in finding:
        return None

    rows = _store().rows("pollution_src")
    src_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    src = {
        "id": src_id,
        "status": "草稿",
        "pending": True,
        "abnormal": True,
        "污染源名称": f"巡河发现-{patrol_entry.get('巡查河段', '未知河段')}",
        "排放口位置": patrol_entry.get("巡查河段", "未知"),
        "主要污染物": finding[:20],
        "排放规律": "间歇性排放",
        "登记编号": f"POLL-{src_id:04d}",
        "负责人": patrol_entry.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"由巡河记录{patrol_entry.get('id')}发现",
        "_source_patrol_id": patrol_entry.get("id"),
    }
    rows.append(src)
    return src


def create_justice_case_from_patrol(
    patrol_entry: dict[str, Any],
) -> dict[str, Any] | None:
    """巡河发现严重问题时新建执法案件。

    交叉模块流程：巡河记录 → 执法案件
    """
    finding = patrol_entry.get("发现问题", "")
    if not finding or "违法" not in finding and "严重" not in finding:
        return None

    rows = _store().rows("justice_case")
    case_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    case = {
        "id": case_id,
        "status": "草稿",
        "pending": True,
        "abnormal": True,
        "案由描述": f"巡河发现:{finding[:40]}",
        "当事人": patrol_entry.get("当事人", "待确认"),
        "处罚依据": "《水污染防治法》",
        "处罚金额": 10.0,
        "登记编号": f"JUST-{case_id:04d}",
        "负责人": patrol_entry.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"由巡河记录{patrol_entry.get('id')}发现问题",
        "_source_patrol_id": patrol_entry.get("id"),
    }
    rows.append(case)
    return case


# ============================================================
# 督办整改 → 整改进展/生态修复
# ============================================================

def check_rectify_deadline(rectify_order: dict[str, Any]) -> dict[str, Any]:
    """检查督办单整改期限。

    规则：已确认的督办单，若过期未完成整改，标记为超期。
    """
    deadline_str = rectify_order.get("整改期限", "")
    try:
        deadline = datetime.strptime(deadline_str, "%Y-%m-%d")
    except (ValueError, TypeError):
        return {"overdue": False, "days_remaining": None}

    days_remaining = (deadline - datetime.now()).days
    return {
        "overdue": days_remaining < 0,
        "days_remaining": days_remaining,
        "deadline": deadline_str,
    }


def auto_create_eco_restore_from_rectify(
    rectify_order: dict[str, Any],
) -> dict[str, Any] | None:
    """督办单涉及生态破坏时，触发生态修复项目。

    交叉模块流程：督办整改 → 生态修复
    """
    problem = rectify_order.get("污染问题", "")
    eco_keywords = ["生态", "植被", "水体", "栖息地", "湿地", "藻华", "底泥"]
    if not any(kw in problem for kw in eco_keywords):
        return None

    rows = _store().rows("eco_restore")
    restore_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    restore = {
        "id": restore_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "修复水域": rectify_order.get("污染问题", "")[:20],
        "修复方案": f"对应督办{rectify_order.get('id')}的生态修复方案",
        "植被恢复": "沉水+挺水植物复合群落",
        "投放物种": "鲢鳙鱼苗500尾",
        "登记编号": f"ECO_-{restore_id:04d}",
        "负责人": rectify_order.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"由督办单{rectify_order.get('id')}自动发起",
        "_source_rectify_id": rectify_order.get("id"),
    }
    rows.append(restore)
    return restore


# ============================================================
# 生态修复 → 修复验收
# ============================================================

def auto_create_restore_check(
    eco_restore_entry: dict[str, Any],
) -> dict[str, Any] | None:
    """生态修复项目完成后生成验收报告。

    交叉模块流程：生态修复 → 修复验收
    """
    if eco_restore_entry.get("status") != "已确认":
        return None

    rows = _store().rows("restore_check")
    check_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    check = {
        "id": check_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "验收日期": datetime.now().strftime("%Y-%m-%d"),
        "水质复测": "待检测",
        "植被覆盖率": "0%",
        "生态评分": "0",
        "登记编号": f"REST-{check_id:04d}",
        "负责人": eco_restore_entry.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"由修复项目{eco_restore_entry.get('id')}发起验收",
        "_source_eco_restore_id": eco_restore_entry.get("id"),
        "_restore_water": eco_restore_entry.get("修复水域", ""),
    }
    rows.append(check)
    return check


# ============================================================
# 修复验收 → 水质复测关联
# ============================================================

def link_restore_check_to_water_quality(
    restore_check_entry: dict[str, Any],
) -> dict[str, Any] | None:
    """为修复验收创建关联的水质复测记录。

    交叉模块流程：修复验收 → 水质检测
    """
    water_name = restore_check_entry.get("_restore_water", "") or \
        restore_check_entry.get("备注说明", "")
    rows = _store().rows("water_quality")
    wq_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    wq = {
        "id": wq_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "采样日期": datetime.now().strftime("%Y-%m-%d"),
        "pH值": "0",
        "溶解氧": "0",
        "氨氮浓度": "0",
        "所属水域": water_name,
        "登记编号": f"WATE-{wq_id:04d}",
        "负责人": restore_check_entry.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"修复验收{restore_check_entry.get('id')}关联的水质复测",
        "_source_restore_check_id": restore_check_entry.get("id"),
    }
    rows.append(wq)
    return wq


# ============================================================
# 监测站点 → 水质检测关联
# ============================================================

def get_station_context_for_water_quality(
    station_name: str,
) -> dict[str, Any] | None:
    """根据监测站点名称获取设备信息，供水质检测参考。

    交叉模块流程：监测站点 → 水质检测
    """
    for station in _store().rows("monitor_stn"):
        if station.get("站点名称") == station_name:
            return {
                "station_id": station.get("id"),
                "device_model": station.get("设备型号", ""),
                "install_date": station.get("安装日期", ""),
                "maintenance_cycle": station.get("运维周期", ""),
            }
    return None


def check_station_maintenance_overdue() -> list[dict[str, Any]]:
    """检查监测站点运维是否超期。

    规则：安装日期距今超过运维周期天数则视为需维护。
    """
    overdue_stations = []
    for station in _store().rows("monitor_stn"):
        install_date_str = station.get("安装日期", "")
        cycle_str = station.get("运维周期", "")
        try:
            install_date = datetime.strptime(install_date_str, "%Y-%m-%d")
            cycle_days = parse_numeric(cycle_str) or 90
        except (ValueError, TypeError):
            continue

        elapsed = (datetime.now() - install_date).days
        next_maintenance = timedelta(days=cycle_days)
        if elapsed > cycle_days:
            overdue_stations.append({
                "station_id": station.get("id"),
                "station_name": station.get("站点名称", ""),
                "install_date": install_date_str,
                "cycle_days": cycle_days,
                "days_overdue": elapsed - cycle_days,
            })
    return overdue_stations


# ============================================================
# 藻华防控 → 水质检测趋势
# ============================================================

def get_algae_trend_for_water_body(water_name: str) -> dict[str, Any]:
    """查询指定水域的藻华防控趋势，供水质检测分析。

    交叉模块流程：藻华防控 → 水质检测
    """
    algae_records = [
        r for r in _store().rows("algae_ctrl")
        if r.get("爆发水域") == water_name
    ]

    if not algae_records:
        return {"water_name": water_name, "record_count": 0, "latest_density": None}

    latest = max(algae_records, key=lambda r: r.get("id", 0))
    densities = [parse_numeric(r.get("藻类密度", 0)) or 0 for r in algae_records]
    total_salvage = sum(parse_numeric(r.get("打捞数量", 0)) or 0 for r in algae_records)

    return {
        "water_name": water_name,
        "record_count": len(algae_records),
        "latest_density": parse_numeric(latest.get("藻类密度")),
        "latest_level": latest.get("预警级别", ""),
        "avg_density": sum(densities) / len(densities) if densities else 0,
        "trend": "上升" if len(densities) >= 2 and densities[-1] > densities[-2] else "下降",
        "total_salvage": total_salvage,
    }


# ============================================================
# 底泥治理 → 生态修复
# ============================================================

def link_sediment_to_eco_restore(
    sediment_entry: dict[str, Any],
) -> dict[str, Any] | None:
    """底泥治理项目关联生态修复计划。

    交叉模块流程：底泥治理 → 生态修复
    """
    if sediment_entry.get("status") != "已确认":
        return None

    rows = _store().rows("eco_restore")
    restore_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    segment = sediment_entry.get("清淤河段", "")
    thickness = sediment_entry.get("淤泥厚度", "")

    restore = {
        "id": restore_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "修复水域": segment,
        "修复方案": f"底泥清淤后生态恢复：{segment}，清淤厚度{thickness}",
        "植被恢复": "河岸带植被重建",
        "投放物种": "本地鱼类种群恢复",
        "登记编号": f"ECO_-{restore_id:04d}",
        "负责人": sediment_entry.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"由底泥治理项目{sediment_entry.get('id')}关联发起",
        "_source_sediment_id": sediment_entry.get("id"),
    }
    rows.append(restore)
    return restore


# ============================================================
# 公众举报 → 督办整改
# ============================================================

# 附属台账：不属于18个业务模块，但承载“举报—督办”的来源关联和审计轨迹。
RECEIPT_TABLE = "rectify_transfer_receipts"
ACCEPTANCE_TABLE = "rectify_acceptances"
CORRECTION_TABLE = "public_report_corrections"


def _report_no(report: dict[str, Any]) -> str:
    no = str(report.get("登记编号") or "").strip()
    if not no and report.get("id") is not None:
        # 通过统一登记接口新建的举报可能还没写登记编号，用稳定编号兜底，
        # 保证来源关联、回执和详情展示都能对得上号。
        no = f"PUBL-{int(report.get('id')):04d}"
        report["登记编号"] = no
    return no


def _row_no(order: dict[str, Any]) -> str:
    no = str(order.get("登记编号") or "").strip()
    if not no and order.get("id") is not None:
        no = f"RECT-{int(order.get('id')):04d}"
        order["登记编号"] = no
    return no


def _find_report_by_no(no: str) -> dict[str, Any] | None:
    if not no:
        return None
    for report in _store().rows("public_report"):
        if _report_no(report) == no:
            return report
    return None


def _receipt_rows() -> list[dict[str, Any]]:
    return _store().aux_rows(RECEIPT_TABLE)


def _acceptance_rows() -> list[dict[str, Any]]:
    return _store().aux_rows(ACCEPTANCE_TABLE)


def _correction_rows() -> list[dict[str, Any]]:
    return _store().aux_rows(CORRECTION_TABLE)


def _receipt_for_order(order: dict[str, Any]) -> dict[str, Any] | None:
    receipt_id = order.get("_transfer_receipt_id")
    if receipt_id is not None:
        for receipt in _receipt_rows():
            if _same_id(receipt.get("id"), receipt_id):
                return receipt
    receipt_no = order.get("转办回执号")
    for receipt in _receipt_rows():
        if _same_id(receipt.get("_rectify_order_id"), order.get("id")) or (
            receipt_no and receipt.get("回执号") == receipt_no
        ):
            return receipt
    return None


def _receipt_for_report(report_id: Any) -> dict[str, Any] | None:
    for receipt in reversed(_receipt_rows()):
        if _same_id(receipt.get("_report_id"), report_id):
            return receipt
    return None


def _acceptance_for_report(report_id: Any) -> dict[str, Any] | None:
    for acceptance in reversed(_acceptance_rows()):
        if _same_id(acceptance.get("_report_id"), report_id):
            return acceptance
    return None


def _acceptance_for_order(order: dict[str, Any]) -> dict[str, Any] | None:
    for acceptance in reversed(_acceptance_rows()):
        if _same_id(acceptance.get("_rectify_order_id"), order.get("id")):
            return acceptance
    return None


def _corrections_for_order(order: dict[str, Any], report_id: Any = None) -> list[dict[str, Any]]:
    corrections = []
    for correction in _correction_rows():
        if _same_id(correction.get("_rectify_order_id"), order.get("id")):
            corrections.append(correction)
        elif report_id is not None and _same_id(correction.get("_report_id"), report_id):
            corrections.append(correction)
    return corrections


def _order_declares_report(order: dict[str, Any], report: dict[str, Any]) -> bool:
    """判断督办单是否来自某条举报。

    兼容历史数据：旧草稿可能只在备注里写了举报登记编号，没有内部关联字段。
    """
    if order.get("_source_report_id") is not None and _same_id(
        order.get("_source_report_id"), report.get("id")
    ):
        return True
    report_no = _report_no(report)
    if report_no and report_no in {
        str(order.get("举报来源") or ""),
        str(order.get("_source_report_no") or ""),
        str(order.get("转办来源") or ""),
    }:
        return True
    remark = str(order.get("备注说明") or "")
    if report_no and report_no in remark:
        return True
    if f"公众举报{report.get('id')}受理" in remark:
        return True
    receipt = _receipt_for_order(order)
    if receipt is not None and _same_id(receipt.get("_report_id"), report.get("id")):
        return True
    return False


def _link_order_to_report(order: dict[str, Any], report: dict[str, Any]) -> None:
    order["_source_report_id"] = report.get("id")
    order["_source_report_no"] = _report_no(report)
    order["举报来源"] = _report_no(report)
    order["来源类型"] = "公众举报"
    if not order.get("污染问题") and report.get("举报内容"):
        order["污染问题"] = f"公众举报:{str(report.get('举报内容'))[:30]}"
    if not order.get("负责人") and report.get("负责人"):
        order["负责人"] = report.get("负责人")


def _new_receipt(
    order: dict[str, Any],
    report: dict[str, Any],
    operator: str | None,
    *,
    submission: bool = True,
) -> dict[str, Any]:
    receipt_id = max((int(row.get("id", 0)) for row in _receipt_rows()), default=0) + 1
    submitter = (operator or report.get("负责人") or order.get("负责人") or "未署名经办人")
    receipt = {
        "id": receipt_id,
        "回执号": f"XFER-{receipt_id:04d}",
        "登记编号": f"XFER-{receipt_id:04d}",
        "_report_id": report.get("id"),
        "举报记录id": report.get("id"),
        "举报登记编号": _report_no(report),
        "_rectify_order_id": order.get("id"),
        "督办单id": order.get("id"),
        "督办登记编号": _row_no(order),
        "提交人": submitter,
        "提交人列表": [submitter] if submission else [],
        "提交次数": 1 if submission else 0,
        "提交时间": _now_text(),
        "最近提交时间": _now_text() if submission else None,
        "回执状态": "已回执",
        "接收状态": "已接收",
        "补齐转办结果负责人": submitter,
    }
    _receipt_rows().append(receipt)
    order["_transfer_receipt_id"] = receipt_id
    order["转办回执号"] = receipt["回执号"]
    order["转办状态"] = "已回执"
    return receipt


def _ensure_receipt(
    order: dict[str, Any],
    report: dict[str, Any],
    operator: str | None,
    *,
    record_submission: bool,
) -> dict[str, Any]:
    receipt = _receipt_for_order(order)
    if receipt is None:
        return _new_receipt(
            order, report, operator, submission=record_submission)
    if record_submission:
        submitter = (operator or report.get("负责人") or order.get("负责人") or "未署名经办人")
        submitters = receipt.setdefault("提交人列表", [])
        submitters.append(submitter)
        receipt["提交人"] = submitter
        receipt["提交次数"] = int(receipt.get("提交次数", 0)) + 1
        receipt["最近提交时间"] = _now_text()
        receipt["补齐转办结果负责人"] = submitter
    return receipt


def _ensure_acceptance(
    order: dict[str, Any],
    report: dict[str, Any],
) -> dict[str, Any]:
    acceptance = _acceptance_for_report(report.get("id"))
    if acceptance is not None:
        return acceptance
    acceptance_id = max((int(row.get("id", 0)) for row in _acceptance_rows()), default=0) + 1
    acceptance = {
        "id": acceptance_id,
        "受理号": f"SL-{acceptance_id:04d}",
        "_report_id": report.get("id"),
        "举报登记编号": _report_no(report),
        "_rectify_order_id": order.get("id"),
        "督办登记编号": _row_no(order),
        "受理状态": "已受理草稿",
        "受理时间": _now_text(),
    }
    _acceptance_rows().append(acceptance)
    order["_acceptance_id"] = acceptance_id
    order["受理号"] = acceptance["受理号"]
    return acceptance


def _touch_report_link(
    report: dict[str, Any],
    order: dict[str, Any],
    receipt: dict[str, Any],
) -> None:
    report["_rectify_order_id"] = order.get("id")
    report["转办督办号"] = _row_no(order)
    if receipt.get("回执号"):
        report["转办回执号"] = receipt.get("回执号")
    report["转办状态"] = "已下达" if order.get("status") == "已确认" else (
        "已回执" if receipt.get("回执号") else "待回执")
    report["转办时间"] = (
        receipt.get("最近提交时间") or receipt.get("提交时间"))


def ensure_source_links() -> None:
    """补齐历史举报与督办草稿之间的来源关联。

    旧数据可能只在督办单备注里提到举报登记编号，导致举报详情和督办工作台
    都找不到对方。这里按登记编号/备注做一次幂等回填，并补建转办回执与受理记录。
    已经带来源关联但还没有回执的单据视为“转办提交中”，只标记待回执，不伪造回执。
    """
    with _TRANSFER_LOCK:
        _ensure_source_links_locked()


def _ensure_source_links_locked() -> None:
    orders = _store().rows("rectify_order")
    for order in orders:
        declared = (
            order.get("_source_report_id") is not None
            or bool(str(order.get("举报来源") or "").strip())
        )
        if order.get("_source_report_id") is not None:
            report = _store().find("public_report", order.get("_source_report_id"))
            if report is None:
                report = _find_report_by_no(str(order.get("举报来源") or ""))
        else:
            report = None
            for candidate in _store().rows("public_report"):
                if _order_declares_report(order, candidate):
                    report = candidate
                    break
        if report is None:
            continue
        _link_order_to_report(order, report)

        receipt = _receipt_for_order(order)
        if receipt is None and not declared:
            # 历史草稿没有真实提交动作，只补建回执关联，不虚构提交次数。
            receipt = _new_receipt(
                order, report, report.get("负责人"), submission=False)
        if receipt is None:
            # 已经提交、只是回执尚未返回：保持待回执状态，正式下达会被拦下。
            order["转办状态"] = "待回执"
            if order.get("status") == "草稿":
                order["pending"] = True
            confirmation = _acceptance_for_report(report.get("id"))
            if confirmation is not None:
                _touch_report_link(report, order, {})
            continue

        acceptance = _acceptance_for_report(report.get("id"))
        if acceptance is None:
            acceptance = _ensure_acceptance(order, report)
        if order.get("status") == "已确认":
            order["实际下达号"] = order.get("实际下达号") or _row_no(order)
            receipt["接收状态"] = "已下达"
            receipt["下达号"] = order["实际下达号"]
            if acceptance.get("受理状态") != "已下达":
                acceptance["受理状态"] = "已下达"
                acceptance["下达号"] = order["实际下达号"]
        _touch_report_link(report, order, receipt)

    _consolidate_duplicate_orders()


def _consolidate_duplicate_orders() -> None:
    """同一举报的历史重复草稿只保留一张仍可继续的单据。

    早先两次转办会各建一张草稿（甚至各带一份回执）。这里保留最早的一张
    （已下达的优先），其余没有整改进展的重复草稿合并掉：提交人、次数并入
    同一份转办回执，回执重新指向保留单据，备注里留下合并痕迹。
    """
    orders = _store().rows("rectify_order")
    for report in _store().rows("public_report"):
        linked = [
            order for order in orders
            if _order_declares_report(order, report)
        ]
        issued = [o for o in linked if o.get("status") == "已确认"]
        open_linked = [o for o in linked if o.get("status") in _OPEN_ORDER_STATUSES]
        if issued:
            # 同一举报已经签发，其他还挂在待下达列表里的草稿是历史重复项。
            canonical = issued[0]
            spare = [o for o in open_linked if o is not canonical]
        else:
            if len(open_linked) < 2:
                continue
            canonical = _select_actionable_order(report)
            spare = [o for o in open_linked if o is not canonical]
        if canonical is None or not spare:
            continue
        canonical_receipt = _receipt_for_order(canonical)
        duplicate_ids = []
        for order in spare:
            if _has_progress(order):
                continue
            duplicate_receipt = _receipt_for_order(order)
            if duplicate_receipt is not None:
                if canonical_receipt is None:
                    duplicate_receipt["_rectify_order_id"] = canonical.get("id")
                    duplicate_receipt["督办单id"] = canonical.get("id")
                    duplicate_receipt["督办登记编号"] = _row_no(canonical)
                    canonical["_transfer_receipt_id"] = duplicate_receipt["id"]
                    canonical["转办回执号"] = duplicate_receipt["回执号"]
                    canonical["转办状态"] = duplicate_receipt.get("接收状态", "已回执")
                    canonical_receipt = duplicate_receipt
                else:
                    submitters = canonical_receipt.setdefault("提交人列表", [])
                    submitters.extend(duplicate_receipt.get("提交人列表") or [])
                    canonical_receipt["提交次数"] = (
                        int(canonical_receipt.get("提交次数", 0))
                        + int(duplicate_receipt.get("提交次数", 0))
                    )
                    latest = duplicate_receipt.get("最近提交时间")
                    if latest:
                        canonical_receipt["最近提交时间"] = latest
                        canonical_receipt["补齐转办结果负责人"] = duplicate_receipt.get(
                            "补齐转办结果负责人",
                            canonical_receipt.get("补齐转办结果负责人"),
                        )
                    _receipt_rows().remove(duplicate_receipt)
            duplicate_ids.append(int(order.get("id", 0)))
            orders.remove(order)
        if duplicate_ids:
            canonical.setdefault("_merged_duplicate_ids", []).extend(duplicate_ids)
            note = f"合并重复督办草稿：{', '.join(f'id={i}' for i in duplicate_ids)}"
            canonical["备注说明"] = (
                f"{canonical.get('备注说明', '')}；{note}" if canonical.get("备注说明") else note
            )
            # 被下达单吸收的草稿不再占用待下达列表。
            canonical["pending"] = canonical.get("status") == "草稿"
        if canonical_receipt is not None:
            acceptance = _acceptance_for_report(report.get("id"))
            if acceptance is not None:
                acceptance["_rectify_order_id"] = canonical.get("id")
                acceptance["督办登记编号"] = _row_no(canonical)
            _touch_report_link(report, canonical, canonical_receipt)


def _has_progress(order: dict[str, Any]) -> bool:
    order_no = str(order.get("登记编号") or "")
    if not order_no:
        return False
    return any(
        str(row.get("对应督办") or "") == order_no
        for row in _store().rows("rectify_prog")
    )


def _find_merged_into(order_id: int) -> dict[str, Any] | None:
    """被合并掉的旧草稿 → 现在应当继续办理的那张督办单。"""
    for order in _store().rows("rectify_order"):
        merged = order.get("_merged_duplicate_ids") or []
        if any(_same_id(row_id, order_id) for row_id in merged):
            return order
    return None


def _select_actionable_order(report: dict[str, Any]) -> dict[str, Any] | None:
    """同一条举报只返回一张仍可继续办理的督办单。

    已撤回的历史单不再占用名额；已下达的单要优先返回，避免重试时新开草稿。
    """
    candidates = [
        order for order in _store().rows("rectify_order")
        if _order_declares_report(order, report) and order.get("status") != "已撤回"
    ]
    if not candidates:
        return None
    issued = [order for order in candidates if order.get("status") == "已确认"]
    pool = issued or candidates
    return sorted(pool, key=lambda order: int(order.get("id", 0)))[0]


def _new_rectify_order_for_report(report: dict[str, Any]) -> dict[str, Any]:
    order_id = _next_id("rectify_order")
    report_content = str(report.get("举报内容") or "")
    responsible = str(report.get("责任单位") or "").strip()
    if not responsible:
        conclusion = str(report.get("处理结论") or "").strip()
        responsible = conclusion[:20] if conclusion else "待确认"
    order = {
        "id": order_id,
        "status": "草稿",
        "pending": True,
        "abnormal": True,
        "污染问题": f"公众举报:{report_content[:30]}",
        "责任单位": responsible,
        "整改期限": (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d"),
        "执法依据": "《环境保护法》",
        "登记编号": f"RECT-{order_id:04d}",
        "负责人": report.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"由公众举报{report.get('id')}受理后发起",
        "_source_report_id": report.get("id"),
        "_source_report_no": _report_no(report),
        "举报来源": _report_no(report),
        "来源类型": "公众举报",
        "转办状态": "已回执",
        "补正已收到": False,
    }
    # 与 transfer_public_report 保持同一把提交锁：draft 计入“可下达”前
    # 回执必须已经落库，重试不会落在“有草稿、无回执”的空档。
    _store().rows("rectify_order").append(order)
    return order


def transfer_public_report(
    report_id: int,
    *,
    operator: str | None = None,
    report_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把一条已受理举报转办为督办草稿。

    这是幂等操作：同一举报无论由一个还是两个经办人重复提交，都只会得到
    同一张可下达的督办单；重复提交会复用原草稿并补回缺失的回执。
    """
    with _TRANSFER_LOCK:
        ensure_source_links()
        report = report_entry
        if report is None or not _same_id(report.get("id"), report_id):
            report = _store().find("public_report", report_id)
        if report is None:
            return {
                "ok": False,
                "report_id": report_id,
                "created": False,
                "reused": False,
                "rectify_order_created": None,
                "rectify_order": None,
                "transfer_receipt": None,
                "message": f"举报记录{report_id}不存在或已归档",
            }
        if report.get("status") != "已确认":
            # 未受理举报不得产生督办草稿，也不会误用同正文举报的来源关联。
            return {
                "ok": False,
                "report_id": report.get("id"),
                "created": False,
                "reused": False,
                "rectify_order_created": None,
                "rectify_order": None,
                "transfer_receipt": None,
                "message": "举报尚未受理，无法发起督办",
            }

        order = _select_actionable_order(report)
        created = False
        if order is None:
            order = _new_rectify_order_for_report(report)
            created = True
        else:
            _link_order_to_report(order, report)
        if order.get("status") != "已确认" and not str(order.get("责任单位") or "").strip():
            # 只有未下达草稿可以随举报补齐责任单位；已下达文书保持原文。
            order["责任单位"] = str(report.get("责任单位") or "待确认")

        receipt = _ensure_receipt(
            order, report, operator, record_submission=True)
        acceptance = _ensure_acceptance(order, report)
        if not created:
            acceptance.setdefault("_rectify_order_id", order.get("id"))
        _touch_report_link(report, order, receipt)

        if order.get("status") == "已确认":
            message = (
                f"举报{_report_no(report)}已转办为督办单{_row_no(order)}并已下达，"
                f"保留原单（实际下达号{order.get('实际下达号') or _row_no(order)}）"
            )
        elif created:
            message = f"举报{_report_no(report)}已转办为督办草稿{_row_no(order)}"
        else:
            message = (
                f"举报{_report_no(report)}已有督办草稿{_row_no(order)}，"
                f"本次复用原单，回执号{receipt.get('回执号')}"
            )
        return {
            "ok": True,
            "report_id": report.get("id"),
            "created": created,
            "reused": not created,
            "rectify_order_created": order,
            "rectify_order": order,
            "transfer_receipt": receipt,
            "回执": receipt,
            "acceptance": acceptance,
            "message": message,
        }


def auto_create_rectify_from_public_report(
    public_report_entry: dict[str, Any],
) -> dict[str, Any] | None:
    """公众举报受理后自动发起督办整改（兼容旧调用）。

    交叉模块流程：公众举报 → 督办整改
    """
    result = transfer_public_report(
        public_report_entry.get("id"),
        report_entry=public_report_entry,
    )
    return result.get("rectify_order_created") if result.get("ok") else None


def correct_public_report(
    report_id: int,
    *,
    responsible_unit: str | None = None,
    operator: str | None = None,
    note: str | None = None,
    previous_unit: str | None = None,
) -> dict[str, Any]:
    """从原举报追加一条受理更正。

    未下达的草稿直接改为更正后的责任单位；已经下达的文书只追加更正记录，
    污染问题、经手人、责任单位和原状态都保持原样。
    """
    if not str(responsible_unit or "").strip():
        return {"ok": False, "message": "缺少更正后的责任单位"}
    with _TRANSFER_LOCK:
        ensure_source_links()
        report = _store().find("public_report", report_id)
        if report is None:
            return {"ok": False, "message": f"举报记录{report_id}不存在或已归档"}
        if report.get("status") == "已撤回":
            return {"ok": False, "message": "举报已撤回，不能追加受理更正"}

        order = _select_actionable_order(report)
        earlier = (
            previous_unit
            if previous_unit is not None
            else (order.get("责任单位") if order else report.get("责任单位"))
        )
        previous = str(earlier or "").strip()
        if not previous:
            previous = str(report.get("处理结论") or "待确认")[:20]

        new_unit = str(responsible_unit).strip()
        if order is None and previous == new_unit:
            return {
                "ok": True,
                "duplicate": True,
                "message": "举报责任单位无需更正",
                "rectify_order": None,
                "corrections": [],
            }

        correction_id = max(
            (int(row.get("id", 0)) for row in _correction_rows()), default=0) + 1
        issued = order is not None and order.get("status") == "已确认"
        correction = {
            "id": correction_id,
            "更正号": f"CORR-{correction_id:04d}",
            "_report_id": report.get("id"),
            "举报登记编号": _report_no(report),
            "_rectify_order_id": order.get("id") if order else None,
            "督办登记编号": _row_no(order) if order else "",
            "更正前责任单位": previous,
            "更正后责任单位": new_unit,
            "更正说明": note or "",
            "提交人": operator or report.get("负责人") or "未署名经办人",
            "提交时间": _now_text(),
            "接收状态": "已收到",
            "补正已收到": True,
            "追加至已下达文书": issued,
            "改写范围": "已下达文书仅追加，原文未改写" if issued else "未下达草稿随更正更新",
        }

        report.setdefault("原责任单位", previous)
        report["责任单位"] = new_unit
        report["补正已收到"] = True
        report["最近补正号"] = correction["更正号"]

        if order is not None:
            if not issued:
                order["责任单位"] = new_unit
            # 已下达的单只追加受理更正，污染问题/经手人/原状态/原责任单位都不改。
            order.setdefault("受理更正", []).append({
                "更正号": correction["更正号"],
                "更正前责任单位": previous,
                "更正后责任单位": new_unit,
                "提交人": correction["提交人"],
                "提交时间": correction["提交时间"],
                "说明": "已下达文书仅追加受理更正，原文未改写"
                        if issued else "未下达草稿已按更正更新责任单位",
            })
            order["补正已收到"] = True
            order["最近补正号"] = correction["更正号"]
            receipt = _receipt_for_order(order)
            if receipt is not None:
                receipt["补正已收到"] = True
                receipt["最近补正号"] = correction["更正号"]
            acceptance = _acceptance_for_report(report.get("id"))
            if acceptance is not None:
                acceptance["补正已收到"] = True
                acceptance["最近补正号"] = correction["更正号"]
        _correction_rows().append(correction)
        return {
            "ok": True,
            "duplicate": False,
            "correction": correction,
            "更正确认": correction,
            "rectify_order": order,
            "report": report,
            "message": (
                f"举报{_report_no(report)}责任单位已由{previous}更正为{new_unit}"
                + ("，已下达文书仅追加更正，原文未改写" if issued else "，未下达草稿已同步更新")
            ),
        }


def _issued_number(order: dict[str, Any]) -> str | None:
    if order.get("status") != "已确认":
        return order.get("实际下达号")
    return str(order.get("实际下达号") or _row_no(order))


def _old_draft_until(order: dict[str, Any]) -> str | None:
    if order.get("status") == "已确认":
        return None
    deadline = str(order.get("整改期限") or "").strip()
    return f"{deadline} 23:59:59" if deadline else "长期（未设整改期限）"


def public_report_detail(report_id: int) -> dict[str, Any] | None:
    ensure_source_links()
    report = _store().find("public_report", report_id)
    if report is None:
        return None
    detail = dict(report)
    receipt = _receipt_for_report(report.get("id"))
    acceptance = _acceptance_for_report(report.get("id"))
    order = None
    if acceptance is not None:
        order = _store().find("rectify_order", acceptance.get("_rectify_order_id"))
    if order is None:
        order = _select_actionable_order(report)
    corrections = [
        dict(row) for row in _correction_rows()
        if _same_id(row.get("_report_id"), report.get("id"))
    ]
    detail.update({
        "转办回执": receipt,
        "transfer_receipt": receipt,
        "督办单": order,
        "rectify_order": order,
        "实际受理草稿": acceptance,
        "acceptance": acceptance,
        "已经收到的改正": corrections,
        "已收到改正": corrections,
        "补正已收到": bool(corrections) or bool(report.get("补正已收到")),
        "负责补齐转办结果的人": (receipt or {}).get("补齐转办结果负责人")
        or (order or {}).get("负责人")
        or report.get("负责人"),
        "实际下达号": _issued_number(order) if order else None,
    })
    return detail


def rectify_order_detail(order_id: int) -> dict[str, Any] | None:
    ensure_source_links()
    order = _store().find("rectify_order", order_id)
    if order is None:
        # 旧草稿已被合并：指向仍然可办理的那张单，并说明合并去向。
        merged_into = _find_merged_into(order_id)
        if merged_into is None:
            return None
        order = merged_into
        order_id = merged_into.get("id")
    detail = dict(order)
    report = None
    if order.get("_source_report_id") is not None:
        report = _store().find("public_report", order.get("_source_report_id"))
    if report is None and order.get("举报来源"):
        report = _find_report_by_no(str(order.get("举报来源")))
    receipt = _receipt_for_order(order)
    if report is None and receipt is not None:
        report = _store().find("public_report", receipt.get("_report_id"))
    acceptance = _acceptance_for_order(order)
    if acceptance is None and report is not None:
        acceptance = _acceptance_for_report(report.get("id"))
    corrections = _corrections_for_order(order, report.get("id") if report else None)
    for correction in corrections:
        if not correction.get("督办登记编号") and order.get("登记编号"):
            correction["督办登记编号"] = order.get("登记编号")

    blocking_reasons: list[str] = []
    if order.get("status") == "已确认":
        blocking_reasons.append("督办单已下达，旧草稿不可继续")
    elif order.get("status") == "已撤回":
        blocking_reasons.append("督办单已撤回")
    if report is not None and report.get("status") != "已确认":
        blocking_reasons.append("公众举报尚未受理")
    if order.get("举报来源") or order.get("_source_report_id") is not None or receipt is not None:
        if receipt is None:
            blocking_reasons.append("督办转办回执尚未返回")
        elif receipt.get("回执状态") != "已回执":
            blocking_reasons.append("督办转办回执尚未返回")
        if acceptance is None:
            blocking_reasons.append("未找到实际受理的督办草稿")
        elif not _same_id(acceptance.get("_rectify_order_id"), order.get("id")):
            blocking_reasons.append("实际受理的督办草稿与当前单据不一致")

    detail.update({
        "举报来源": _report_no(report) if report else order.get("举报来源", ""),
        "source": {
            "report_id": report.get("id") if report else None,
            "report_no": _report_no(report) if report else "",
            "status": report.get("status") if report else None,
        } if report else None,
        "公众举报": report,
        "转办回执": receipt,
        "transfer_receipt": receipt,
        "实际受理草稿": acceptance,
        "acceptance": acceptance,
        "负责补齐转办结果的人": (receipt or {}).get("补齐转办结果负责人")
        or order.get("负责人", ""),
        "补齐转办结果负责人": (receipt or {}).get("补齐转办结果负责人")
        or order.get("负责人", ""),
        "已经收到的改正": corrections,
        "已收到改正": corrections,
        "补正已收到": bool(corrections) or bool(order.get("补正已收到")),
        "实际下达号": _issued_number(order),
        "旧草稿可继续至": _old_draft_until(order),
        "旧草稿可继续": order.get("status") in _OPEN_ORDER_STATUSES,
        "可下达": not blocking_reasons,
        "不可下达原因": blocking_reasons,
    })
    return detail


def issue_rectify_order(
    order_id: int,
    *,
    operator: str | None = None,
) -> dict[str, Any]:
    """正式下达督办单：核对举报来源、转办回执和实际受理的草稿。"""
    with _TRANSFER_LOCK:
        ensure_source_links()
        order = _store().find("rectify_order", order_id)
        if order is None:
            # 被合并的旧草稿：把下达请求转到仍然有效的那一张单上。
            merged_into = _find_merged_into(order_id)
            if merged_into is not None:
                result = issue_rectify_order(merged_into.get("id"), operator=operator)
                result["merged_from_order_id"] = order_id
                result["message"] = (
                    f"旧草稿{order_id}已合并至督办单{merged_into.get('登记编号')}；"
                    + str(result.get("message", ""))
                )
                return result
            return {
                "ok": False,
                "order": None,
                "message": f"督办单{order_id}不存在或已归档",
            }
        order_no = _row_no(order)
        if order.get("status") == "已确认":
            return {
                "ok": False,
                "order": order,
                "message": (
                    f"督办单{order_no}已下达（实际下达号{_issued_number(order)}），"
                    "本次未重复下达"
                ),
            }
        if order.get("status") == "已撤回":
            return {
                "ok": False,
                "order": order,
                "message": f"督办单{order_no}已撤回，不能下达",
            }

        receipt = _receipt_for_order(order)
        report = None
        if order.get("_source_report_id") is not None:
            report = _store().find("public_report", order.get("_source_report_id"))
        if report is None and order.get("举报来源"):
            report = _find_report_by_no(str(order.get("举报来源")))
        if report is None and receipt is not None:
            report = _store().find("public_report", receipt.get("_report_id"))
        declared_source = bool(
            order.get("_source_report_id") is not None
            or order.get("举报来源")
            or receipt is not None
        )
        if declared_source:
            if report is None:
                return {
                    "ok": False,
                    "order": order,
                    "message": f"督办单{order_no}无法核对公众举报来源，暂不能下达",
                }
            if report.get("status") != "已确认":
                return {
                    "ok": False,
                    "order": order,
                    "message": (
                        f"公众举报{_report_no(report)}尚未受理，"
                        f"督办单{order_no}不能下达"
                    ),
                }
            if receipt is None or receipt.get("回执状态") != "已回执":
                return {
                    "ok": False,
                    "order": order,
                    "message": (
                        f"督办单{order_no}的转办回执尚未返回，"
                        "请从原举报重试转办后再下达"
                    ),
                }
            if not _same_id(receipt.get("_rectify_order_id"), order.get("id")):
                return {
                    "ok": False,
                    "order": order,
                    "message": (
                        f"督办单{order_no}与转办回执{receipt.get('回执号')}记录的"
                        "实际受理草稿不一致，不能下达"
                    ),
                }
            acceptance = _acceptance_for_report(report.get("id"))
            if acceptance is None:
                return {
                    "ok": False,
                    "order": order,
                    "message": (
                        f"督办单{order_no}缺少实际受理记录，"
                        "请从原举报重新转办后再下达"
                    ),
                }
            if not _same_id(acceptance.get("_rectify_order_id"), order.get("id")):
                return {
                    "ok": False,
                    "order": order,
                    "message": (
                        f"督办单{order_no}不是举报{_report_no(report)}实际受理的草稿，"
                        "不能下达"
                    ),
                }

        issued_number = str(order.get("实际下达号") or order_no)
        issued_at = _now_text()
        order["status"] = "已确认"
        order["pending"] = False
        order["实际下达号"] = issued_number
        order["下达时间"] = issued_at
        order["下达人"] = operator or order.get("负责人", "")
        order["下达状态"] = "已下达"
        if receipt is not None:
            receipt["接收状态"] = "已下达"
            receipt["下达号"] = issued_number
            receipt["下达时间"] = issued_at
        acceptance = _acceptance_for_report(report.get("id")) if report else None
        if acceptance is not None:
            acceptance["受理状态"] = "已下达"
            acceptance["下达号"] = issued_number
            acceptance["下达时间"] = issued_at
        if report is not None:
            _touch_report_link(report, order, receipt or {})
            report["转办状态"] = "已下达"
        return {
            "ok": True,
            "order": order,
            "rectify_order": order,
            "report": report,
            "transfer_receipt": receipt,
            "实际下达号": issued_number,
            "message": f"督办单{order_no}已下达，实际下达号{issued_number}",
        }


# ============================================================
# 水体登记 → 采样布点 → 水质检测 关联
# ============================================================

def create_sample_point_for_water_body(
    water_body_entry: dict[str, Any],
) -> dict[str, Any] | None:
    """为已确认水体自动创建采样点。

    交叉模块流程：水体登记 → 采样布点
    """
    if water_body_entry.get("status") != "已确认":
        return None

    rows = _store().rows("sample_point")
    sp_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1

    water_name = water_body_entry.get("水域名称", "")
    basin = water_body_entry.get("所属流域", "")

    sp = {
        "id": sp_id,
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "点位坐标": f"{basin}-{sp_id:02d}",
        "采样深度": "表层0.5m",
        "监测指标": "pH值、溶解氧、氨氮浓度",
        "采样频次": "每周一次",
        "登记编号": f"SAMP-{sp_id:04d}",
        "负责人": water_body_entry.get("负责人", ""),
        "生效版本": "v1",
        "备注说明": f"由水体登记{water_body_entry.get('id')}自动创建采样点",
        "_source_water_body_id": water_body_entry.get("id"),
        "_water_name": water_name,
    }
    rows.append(sp)
    return sp


# ============================================================
# 行政区划/流域统计
# ============================================================

def basin_summary() -> list[dict[str, Any]]:
    """按流域汇总水体与污染数据。"""
    basins: dict[str, dict[str, Any]] = {}
    for wb in _store().rows("water_body"):
        basin = wb.get("所属流域", "未知流域")
        if basin not in basins:
            basins[basin] = {"basin": basin, "water_count": 0, "abnormal_count": 0}
        basins[basin]["water_count"] += 1
        if wb.get("abnormal"):
            basins[basin]["abnormal_count"] += 1
    return list(basins.values())


def cross_module_dashboard() -> dict[str, Any]:
    """生成跨模块仪表板数据。"""
    return {
        "cross_flows_configured": 10,
        "flows": [
            "water_body → sample_point → water_quality",
            "alert_rule × water_quality → alert_event",
            "alert_event → pollution_src → discharge_rec",
            "discharge_rec → rectify_order → rectify_prog",
            "rectify_order → eco_restore → restore_check",
            "river_patrol → pollution_src | justice_case",
            "algae_ctrl → water_quality",
            "monitor_stn → water_quality",
            "sediment → eco_restore",
            "public_report → rectify_order",
        ],
        "personas": {
            "环保专员": sorted(modules_for_persona("环保专员")),
            "检测员": sorted(modules_for_persona("检测员")),
            "治理队长": sorted(modules_for_persona("治理队长")),
        },
        "basin_summary": basin_summary(),
        "total_modules": len(_store().module_names()),
    }