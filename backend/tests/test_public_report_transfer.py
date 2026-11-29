"""Tests for the public-report → rectify-order source linking flow.

覆盖现场故障：同一已受理举报连续两次转办会多出草稿、待下达项重复、
举报与草稿编号对不上、接班人查不回原转办回执。
"""
from __future__ import annotations
import threading


def _accept(store, service, content: str, contact: str = "测试人 000****0000"):
    entry, missing = service.create_entry({
        "举报内容": content,
        "举报人联系": contact,
        "受理日期": "2026-11-29",
    })
    assert not missing
    service.run_action(entry["id"], "受理举报")
    return entry


def _orders_for(store, report_id):
    return [
        row for row in store.rows("rectify_order")
        if row.get("_source_report_id") == report_id
    ]


class TestTransferIsIdempotent:
    def test_two_submissions_yield_one_draft(self, engine, store):
        """同一举报由两位经办人重复提交，只应得到一张草稿。"""
        first = engine.transfer_public_report(1, operator="甲")
        second = engine.transfer_public_report(1, operator="乙")

        # 种子数据里已有一张由该举报受理后发起的草稿 RECT-0004：首次提交应复用它。
        assert first["created"] is False
        assert second["created"] is False
        assert second["reused"] is True
        assert (
            first["rectify_order_created"]["id"]
            == second["rectify_order_created"]["id"]
            == 4
        )
        assert len(_orders_for(store, 1)) == 1

    def test_fresh_report_creates_then_reuses(self, engine, store):
        """没有历史草稿时首次提交创建，后续提交只复用。"""
        first = engine.transfer_public_report(2, operator="甲")
        second = engine.transfer_public_report(2, operator="乙")

        assert first["created"] is True
        assert second["created"] is False
        assert first["rectify_order_created"]["id"] == second["rectify_order_created"]["id"]
        assert len(_orders_for(store, 2)) == 1

    def test_repeated_submissions_share_one_receipt(self, engine, store):
        """两个有效提交都要能查回同一份转办回执。"""
        first = engine.transfer_public_report(1, operator="甲")
        second = engine.transfer_public_report(1, operator="乙")

        receipt = first["transfer_receipt"]
        assert second["transfer_receipt"]["回执号"] == receipt["回执号"]
        assert receipt["提交人列表"] == ["甲", "乙"]
        assert receipt["提交次数"] == 2
        assert receipt["补齐转办结果负责人"] == "乙"
        assert receipt["督办登记编号"] == first["rectify_order_created"]["登记编号"]

    def test_transfer_does_not_duplicate_pending_list(self, engine, store):
        """待下达列表里同一举报只出现一次。"""
        engine.transfer_public_report(1)
        engine.transfer_public_report(1)
        service = engine  # symbol only; list is served by store
        drafts = [
            row for row in store.rows("rectify_order")
            if row.get("_source_report_id") == 1 and row["status"] == "草稿"
        ]
        assert len(drafts) == 1
        assert drafts[0]["登记编号"] == "RECT-0004"

    def test_concurrent_submissions_keep_single_draft(self, engine, store):
        """两个并发提交都落在“已建草稿、回执未返回”的窗口时仍只有一张单。"""
        errors = []

        def submit(operator):
            try:
                engine.transfer_public_report(2, operator=operator)
            except Exception as exc:  # pragma: no cover - 失败时才触发
                errors.append(exc)

        threads = [
            threading.Thread(target=submit, args=(name,))
            for name in ("甲", "乙")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert not errors
        orders = _orders_for(store, 2)
        assert len(orders) == 1
        receipt = engine._receipt_for_order(orders[0])
        assert receipt is not None
        assert receipt["提交人列表"] == ["甲", "乙"]


class TestInterruptedTransfer:
    def test_missing_receipt_blocks_issue_until_retry(self, engine, store):
        """回执尚未返回的窗口里不能下达，从原举报重试后可下达。"""
        order = store.find("rectify_order", 4)
        order["_source_report_id"] = 1
        order["举报来源"] = "PUBL-0001"

        blocked = engine.issue_rectify_order(4)
        assert blocked["ok"] is False
        assert "回执" in blocked["message"]

        retried = engine.transfer_public_report(1, operator="接班人")
        assert retried["created"] is False
        assert retried["rectify_order_created"]["id"] == 4

        issued = engine.issue_rectify_order(4, operator="督办专员")
        assert issued["ok"] is True
        assert issued["实际下达号"] == "RECT-0004"

    def test_retry_after_issue_keeps_original_order_and_status(self, engine, store):
        """已经签发的单在转办重试时保留原单和原状态。"""
        engine.transfer_public_report(1, operator="甲")
        engine.issue_rectify_order(4, operator="督办专员")
        before = dict(store.find("rectify_order", 4))

        retried = engine.transfer_public_report(1, operator="乙")

        after = store.find("rectify_order", 4)
        assert retried["created"] is False
        assert after["id"] == before["id"]
        assert after["status"] == "已确认"
        assert after["污染问题"] == before["污染问题"]
        assert after["责任人"] if "责任人" in before else True
        assert after["负责人"] == before["负责人"]
        assert len(_orders_for(store, 1)) == 1


class TestIssueValidation:
    def test_issue_verifies_report_source_and_acceptance(self, engine, store):
        """正式下达要能核对举报来源和实际受理的督办草稿。"""
        created = engine.transfer_public_report(1, operator="甲")
        order_id = created["rectify_order_created"]["id"]

        result = engine.issue_rectify_order(order_id, operator="督办专员")

        assert result["ok"] is True
        assert result["report"]["登记编号"] == "PUBL-0001"
        detail = engine.rectify_order_detail(order_id)
        assert detail["实际受理草稿"]["受理状态"] == "已下达"
        assert detail["实际下达号"] == detail["登记编号"]

    def test_issue_rejects_order_from_unaccepted_report(self, engine, store):
        """未受理举报不能被当作可下达的来源。"""
        created = engine.transfer_public_report(1, operator="甲")
        order_id = created["rectify_order_created"]["id"]
        store.find("public_report", 1)["status"] = "待确认"

        result = engine.issue_rectify_order(order_id)

        assert result["ok"] is False
        assert "尚未受理" in result["message"]

    def test_issue_rejects_mismatched_acceptance(self, engine, store):
        """实际受理草稿对不上时不能下达。"""
        created = engine.transfer_public_report(1, operator="甲")
        order_id = created["rectify_order_created"]["id"]
        acceptance = engine._acceptance_for_report(1)
        acceptance["_rectify_order_id"] = 999

        result = engine.issue_rectify_order(order_id)

        assert result["ok"] is False
        assert "实际受理" in result["message"]


class TestDetailsForSuccessor:
    def test_report_detail_exposes_receipt_owner_and_issued_no(self, engine, store):
        """接班人从原举报能看到回执、负责人、改正和实际下达号。"""
        engine.transfer_public_report(1, operator="甲")
        engine.correct_public_report(1, responsible_unit="乙单位", operator="接班人")
        engine.issue_rectify_order(4, operator="督办专员")

        detail = engine.public_report_detail(1)

        assert detail["转办回执"]["回执号"].startswith("XFER-")
        assert detail["负责补齐转办结果的人"] == "甲"
        assert detail["实际下达号"] == "RECT-0004"
        assert detail["已经收到的改正"][0]["更正后责任单位"] == "乙单位"
        assert detail["补正已收到"] is True

    def test_order_detail_exposes_source_and_draft_window(self, engine, store):
        """督办工作台详情告诉经办人来源、旧草稿何时还能继续、补正是否收到。"""
        engine.transfer_public_report(1, operator="甲")
        engine.correct_public_report(1, responsible_unit="乙单位", operator="接班人")

        detail = engine.rectify_order_detail(4)

        assert detail["举报来源"] == "PUBL-0001"
        assert detail["公众举报"]["id"] == 1
        assert detail["转办回执"]["回执号"]
        assert detail["旧草稿可继续"] is True
        assert detail["旧草稿可继续至"].startswith(detail["整改期限"])
        assert detail["补正已收到"] is True
        assert detail["可下达"] is True

    def test_order_detail_after_issue_marks_draft_closed(self, engine, store):
        engine.transfer_public_report(1, operator="甲")
        engine.issue_rectify_order(4, operator="督办专员")

        detail = engine.rectify_order_detail(4)

        assert detail["旧草稿可继续"] is False
        assert detail["旧草稿可继续至"] is None
        assert detail["实际下达号"] == "RECT-0004"


class TestCorrections:
    def test_draft_correction_updates_unit(self, engine, store):
        """未下达草稿可以直接更正为乙单位。"""
        engine.transfer_public_report(1, operator="甲")

        result = engine.correct_public_report(
            1, responsible_unit="乙单位", operator="接班人")

        assert result["ok"] is True
        assert store.find("rectify_order", 4)["责任单位"] == "乙单位"
        assert store.find("public_report", 1)["责任单位"] == "乙单位"

    def test_issued_order_keeps_original_but_appends_correction(self, engine, store):
        """已经发出的文书可以追加受理更正，不能改写原文。"""
        engine.transfer_public_report(1, operator="甲")
        engine.issue_rectify_order(4, operator="督办专员")
        before = {key: store.find("rectify_order", 4)[key]
                  for key in ("污染问题", "负责人", "status", "责任单位")}

        result = engine.correct_public_report(
            1, responsible_unit="乙单位", operator="接班人")

        after = store.find("rectify_order", 4)
        assert result["ok"] is True
        for key, value in before.items():
            assert after[key] == value
        correction = after["受理更正"][0]
        assert correction["更正后责任单位"] == "乙单位"
        detail = engine.rectify_order_detail(4)
        assert detail["已经收到的改正"][0]["追加至已下达文书"] is True


class TestSourceIsolation:
    def test_same_content_reports_have_own_sources(self, engine, store):
        """内容相同的不同举报分别受理时各有自己的转办来源。"""
        service = __import__("app.services", fromlist=["service_for"]).service_for(
            "public_report")
        twin = _accept(store, service, "珠江口万顷沙段养殖场排放废水有恶臭")

        first = engine.transfer_public_report(1, operator="甲")
        second = engine.transfer_public_report(twin["id"], operator="乙")

        assert first["rectify_order_created"]["id"] != second["rectify_order_created"]["id"]
        assert second["rectify_order_created"]["_source_report_id"] == twin["id"]
        assert engine.public_report_detail(1)["督办单"]["id"] != \
            engine.public_report_detail(twin["id"])["督办单"]["id"]

    def test_unaccepted_report_leaves_no_draft(self, engine, store):
        """未受理举报不会留下督办草稿。"""
        result = engine.transfer_public_report(3)

        assert result["ok"] is False
        assert result["rectify_order_created"] is None
        assert _orders_for(store, 3) == []

    def test_unaccepted_transfer_does_not_reuse_twin(self, engine, store):
        """未受理举报即使正文相同也不会借用别人的来源。"""
        engine.transfer_public_report(1, operator="甲")
        result = engine.transfer_public_report(3)

        assert result["ok"] is False
        assert result["rectify_order_created"] is None
        assert len(_orders_for(store, 1)) == 1


class TestTransferAPI:
    def test_process_public_report_twice(self, client):
        """接口连做两次转交督办，只多出一张草稿。"""
        first = client.post("/api/biz/process-public-report/1?operator=甲")
        second = client.post("/api/biz/process-public-report/1?operator=乙")

        assert first.status_code == 200
        assert second.status_code == 200
        assert second.json()["created"] is False
        list_payload = client.get("/api/rectify_order").json()
        linked = [
            row for row in list_payload["items"]
            if row.get("_source_report_id") == 1
        ]
        assert len(linked) == 1
        assert linked[0]["id"] == 4

    def test_issue_while_receipt_missing_then_retry_and_correct(self, client):
        """回执未返回时下达被拦下；从原举报重试并把甲更正为乙。"""
        from app import business_engine as be
        from app.store import store

        be.ensure_source_links()
        order = be._new_rectify_order_for_report(store.find("public_report", 2))
        order_id = order["id"]

        blocked = client.post(f"/api/biz/rectify-order/{order_id}/issue")
        assert blocked.status_code == 400
        assert "回执" in blocked.json()["detail"]

        retried = client.post("/api/biz/process-public-report/2?operator=接班人")
        assert retried.status_code == 200
        assert retried.json()["rectify_order_created"]["id"] == order_id

        corrected = client.post(
            "/api/biz/public-report/2/correct",
            params={"responsible_unit": "乙单位", "operator": "接班人"},
        )
        assert corrected.status_code == 200

        issued = client.post(f"/api/biz/rectify-order/{order_id}/issue?operator=督办专员")
        assert issued.status_code == 200
        assert issued.json()["实际下达号"] == order["登记编号"]

        detail = client.get(f"/api/biz/rectify-order/{order_id}/detail").json()
        assert detail["举报来源"] == "PUBL-0002"
        assert detail["负责补齐转办结果的人"] == "接班人"
        assert detail["已经收到的改正"][0]["更正后责任单位"] == "乙单位"
        assert detail["补正已收到"] is True

    def test_report_detail_endpoint(self, client):
        client.post("/api/biz/process-public-report/1?operator=甲")
        payload = client.get("/api/biz/public-report/1/detail").json()

        assert payload["转办回执"]["回执号"]
        assert payload["督办单"]["登记编号"] == "RECT-0004"
        assert payload["负责补齐转办结果的人"] == "甲"

    def test_action_endpoint_routes_issue_through_validation(self, client):
        response = client.post(
            "/api/rectify_order/4/actions",
            json={"action": "下达督办", "operator": "督办专员"},
        )
        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert response.json()["entry"]["实际下达号"] == "RECT-0004"

    def test_action_endpoint_corrects_unit_with_values(self, client):
        response = client.post(
            "/api/public_report/1/actions",
            json={
                "action": "更正责任单位",
                "operator": "接班人",
                "values": {"责任单位": "乙单位"},
            },
        )
        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert response.json()["entry"]["责任单位"] == "乙单位"

    def test_unaccepted_report_action_creates_no_draft(self, client):
        response = client.post(
            "/api/public_report/3/actions",
            json={"action": "转办督办", "operator": "甲"},
        )
        assert response.status_code == 200
        assert response.json()["ok"] is False
        rows = client.get("/api/rectify_order?size=200").json()["items"]
        assert [row for row in rows if row.get("_source_report_id") == 3] == []


class TestLegacyDataHealing:
    def test_duplicate_legacy_drafts_collapse_to_one(self, engine, store):
        """历史遗留的两张重复草稿合并成一张，提交人并入同一回执。"""
        report = store.find("public_report", 1)
        draft_a = store.find("rectify_order", 4)
        engine._link_order_to_report(draft_a, report)
        engine._new_receipt(draft_a, report, "甲")
        draft_b = dict(draft_a)
        draft_b.update({"id": 77, "登记编号": "RECT-0077"})
        for key in ("_transfer_receipt_id", "转办回执号", "_acceptance_id", "受理号"):
            draft_b.pop(key, None)
        store.rows("rectify_order").append(draft_b)
        engine._new_receipt(draft_b, report, "乙")

        engine.ensure_source_links()

        linked = _orders_for(store, 1)
        assert len(linked) == 1
        assert linked[0]["id"] == 4
        assert linked[0]["_merged_duplicate_ids"] == [77]
        receipt = engine._receipt_for_order(linked[0])
        assert receipt["提交人列表"] == ["甲", "乙"]
        assert receipt["提交次数"] == 2
        assert len(engine._receipt_rows()) == 1

    def test_legacy_order_linked_only_by_remark_is_recovered(self, engine, store):
        """只写备注的旧草稿也能被举报详情查回，并补出回执。"""
        store.find("rectify_order", 4).pop("_source_report_id", None)

        detail = engine.public_report_detail(1)

        assert detail["督办单"]["id"] == 4
        assert detail["转办回执"]["回执号"].startswith("XFER-")
        assert engine.rectify_order_detail(4)["举报来源"] == "PUBL-0001"

    def test_merged_draft_detail_points_to_surviving_order(self, engine, store):
        """督办专员手上是旧编号时，详情和下达都能落到保留的督办单。"""
        report = store.find("public_report", 1)
        draft = store.find("rectify_order", 4)
        engine._link_order_to_report(draft, report)
        engine._new_receipt(draft, report, "甲")
        stale = dict(draft)
        stale.update({"id": 88, "登记编号": "RECT-0088"})
        for key in ("_transfer_receipt_id", "转办回执号", "_acceptance_id", "受理号"):
            stale.pop(key, None)
        store.rows("rectify_order").append(stale)
        engine.ensure_source_links()

        detail = engine.rectify_order_detail(88)
        assert detail["id"] == 4

        issued = engine.issue_rectify_order(88, operator="督办专员")
        assert issued["ok"] is True
        assert issued["merged_from_order_id"] == 88
        assert store.find("rectify_order", 4)["status"] == "已确认"
