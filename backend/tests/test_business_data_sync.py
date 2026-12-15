import asyncio
import json
import unittest
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.models import (
    Base,
    Burner,
    BurningTask,
    BusinessSyncChange,
    BusinessSyncPeer,
    BusinessSyncState,
    LoginLog,
    OperationLog,
    Repository,
    Menu,
    Permission,
    Product,
    ProtocolLog,
    ProtocolSession,
    ProtocolTest,
    Record,
    RepositoryProjectMember,
    RepositoryProjectSetting,
    Role,
    RolePermission,
    Script,
    User,
)
from backend.routers import business_sync
from backend.utils import business_data_sync as sync
from backend.utils.db import generate_task_no
from backend.utils.permission import replace_role_permissions
from backend.utils.station_audit import AuditBatch, receive_audit_logs, upload_audit_logs


class BusinessDataSyncTests(unittest.TestCase):
    def setUp(self):
        self.engines = []
        self.sessions = []
        for _ in range(3):
            engine = create_engine(
                "sqlite://",
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
            )
            Base.metadata.create_all(engine)
            self.engines.append(engine)
            self.sessions.append(
                sessionmaker(bind=engine, expire_on_commit=False)()
            )
        self.server, self.client_a, self.client_b = self.sessions
        self.node_patcher = patch.object(sync, "get_repository_sync_node_id", return_value="server-node")
        self.node_patcher.start()

    def tearDown(self):
        self.node_patcher.stop()
        for session in self.sessions:
            session.close()
        for engine in self.engines:
            Base.metadata.drop_all(engine)
            engine.dispose()

    @staticmethod
    def _states(db):
        return [
            sync.state_wire_payload(row)
            for row in db.query(BusinessSyncState).order_by(BusinessSyncState.revision.asc()).all()
        ]

    def _push(self, client, node_id, *, batch_size=100, peer_ip=None):
        outcomes = []
        while rows := sync.pending_business_batch(client, batch_size):
            changes = [sync.change_wire_payload(row) for row in rows]
            results = sync.apply_changes_to_authority(self.server, origin_node_id=node_id, changes=changes, peer_ip=peer_ip)
            _, errors = sync.apply_canonical_states(self.server, [result["canonical"] for result in results])
            self.assertEqual(errors, [])
            self.server.commit()
            sync.mark_push_results(client, results)
            client.commit()
            outcomes.extend(result["outcome"] for result in results)
        return outcomes

    def test_two_stations_first_burn_same_user_and_artifact(self):
        for db in self.sessions:
            db.add(Repository(sync_uuid="firmware", project_key="proj_demo", name="demo.bin"))
            db.commit()
        self.server.add(User(username="operator", password_hash="unused"))
        self.server.commit()
        sync.publish_authoritative_changes(self.server)
        for client in (self.client_a, self.client_b):
            sync.apply_canonical_states(client, self._states(self.server))
            client.commit()
        for station, client in (("A", self.client_a), ("B", self.client_b)):
            client.add(Record(created_by_user_id=1, repository_id=1, software_name="demo.bin",
                              type="burn", log_data=station, operation_time=datetime(2026, 12, 15)))
            client.commit()
            sync.capture_local_business_changes(client)
            ip = "192.0.2.3" if station == "A" else "192.0.2.4"
            self.assertEqual(self._push(client, station, peer_ip=ip), ["applied"])
        for db in self.sessions:
            if db is not self.server:
                sync.apply_canonical_states(db, self._states(self.server))
                db.commit()
            self.assertEqual(sorted((r.ip_address, r.log_data) for r in db.query(Record)),
                             [("192.0.2.3", "A"), ("192.0.2.4", "B")])
            self.assertEqual(sync.capture_local_business_changes(db), 0)

    def test_audit_retries_after_lost_ack_without_broadcasting(self):
        now = datetime(2026, 12, 15)
        client = self.client_a
        client.add_all([LoginLog(login_time=now, log_type="login"),
                        OperationLog(operation_time=now, action="test")])
        client.commit()

        def send(config, path, payload):
            self.assertTrue(path.endswith("/audit"))
            accepted = receive_audit_logs(self.server, AuditBatch(**payload), "A", "192.0.2.3")
            self.server.commit()
            return {"accepted": accepted}

        def lost_ack(*args, **kwargs):
            send(*args, **kwargs)
            raise TimeoutError()

        with self.assertRaises(TimeoutError):
            upload_audit_logs(client, {}, lost_ack)
        self.assertEqual(upload_audit_logs(client, {}, send), 2)
        self.assertEqual(upload_audit_logs(client, {}, send), 0)
        for model in (LoginLog, OperationLog):
            self.assertEqual(self.server.query(model).one().ip_address, "192.0.2.3")
        self.assertEqual(sync.capture_local_business_changes(self.server), 0)
        self.assertEqual(self._states(self.server), [])

    def test_distinct_offline_tasks_with_the_same_local_number_are_preserved(self):
        created_at = datetime(2026, 12, 11, 10)
        for db in self.sessions:
            db.execute(text("CREATE UNIQUE INDEX uq_tasks_task_no ON tasks (task_no)"))
            db.commit()
        for db, node_id in ((self.client_a, "client-a"), (self.client_b, "client-b")):
            task_no = generate_task_no(db, created_at)
            self.assertEqual(task_no, "20261211001")
            db.add(BurningTask(task_no=task_no, software_name=f"{node_id}.hex", created_at=created_at))
            db.commit()
            with patch.object(sync, "get_repository_sync_node_id", return_value=node_id):
                sync.capture_local_business_changes(db)
            self.assertEqual(self._push(db, node_id), ["applied"])

        expected = [("20261211001", "client-a.hex"), ("20261211002", "client-b.hex")]
        for db in (self.client_a, self.client_b):
            self.assertEqual(sync.apply_canonical_states(db, self._states(self.server))[1], [])
            self.assertEqual(db.query(BurningTask.task_no, BurningTask.software_name).order_by(BurningTask.task_no).all(), expected)
        self.assertEqual(self.server.query(BurningTask.task_no, BurningTask.software_name).order_by(BurningTask.task_no).all(), expected)

        # A local edit after renumbering still updates its original task UUID.
        self.client_b.query(BurningTask).filter_by(software_name="client-b.hex").one().result = "verified"
        self.client_b.commit()
        with patch.object(sync, "get_repository_sync_node_id", return_value="client-b"):
            self.assertEqual(sync.capture_local_business_changes(self.client_b), 1)
        self.assertEqual(self._push(self.client_b, "client-b"), ["applied"])
        self.assertEqual(self.server.query(BurningTask).filter_by(task_no="20261211002").one().result, "verified")

    def test_same_node_offline_edits_use_the_preceding_receipt(self):
        self.server.add(Product(name="同步板卡", chip_type="ARM", chip_model="initial", serial_number="OFFLINE"))
        self.server.commit()
        sync.publish_authoritative_changes(self.server)
        self.assertEqual(sync.apply_canonical_states(self.client_a, self._states(self.server))[1], [])
        self.client_a.commit()
        product = self.client_a.query(Product).one()
        with patch.object(sync, "get_repository_sync_node_id", return_value="client-a"):
            for minute, name in ((1, "first"), (2, "second"), (1, "first")):
                product.chip_model = name
                product.updated_at = datetime(2026, 12, 11, 10, minute)
                self.client_a.commit()
                self.assertEqual(sync.capture_local_business_changes(self.client_a), 1)
        self.assertEqual(self._push(self.client_a, "client-a"), ["applied"] * 3)
        self.assertEqual(self.server.query(Product).one().chip_model, "first")
        self.assertEqual(self.client_a.query(Product).one().chip_model, "first")
        self.assertEqual(sync.apply_canonical_states(self.client_b, self._states(self.server))[1], [])
        self.assertEqual(self.client_b.query(Product).one().chip_model, "first")

    def test_first_sync_pulls_newer_dependencies_across_pages(self):
        role = Role(name="offline-operator", status=1, data_scope="self")
        self.server.add(role)
        self.server.flush()
        self.server.add(User(username="sync-operator", password_hash="test-hash", role_id=role.id))
        self.server.commit()
        sync.publish_authoritative_changes(self.server)
        role.description = "changed after the user was published"
        self.server.commit()
        sync.publish_authoritative_changes(self.server)
        states = self._states(self.server)
        self.assertEqual([item["entity_type"] for item in states], ["user", "role"])
        config = {"enabled": True, "role": "client", "server_base_url": "http://test", "batch_size": 1}
        pages = []

        def request(_config, path, **_kwargs):
            if path.endswith("/health"):
                return {"protocol_version": 1, "node_id": "server-node", "server_instance_id": "server-epoch"}
            after = int(parse_qs(urlsplit(path).query)["after_revision"][0])
            response = asyncio.run(business_sync.peer_pull(None, after, 1, self.server))["data"]
            pages.append(response)
            return response

        with (
            patch.object(business_sync, "get_repository_sync_node_id", return_value="client-b"),
            patch.object(business_sync, "SessionLocal", sessionmaker(bind=self.engines[2])),
            patch.object(business_sync, "_get_repository_data_sync_config", return_value=config),
            patch.object(business_sync, "_require_server", return_value={**config, "role": "server"}),
            patch.object(business_sync, "require_repository_sync_request"),
            patch.object(business_sync, "_get_repository_server_instance_id", return_value="server-epoch"),
            patch.object(business_sync, "_repository_peer_request_json", side_effect=request),
        ):
            result = business_sync.run_sync_once()

        self.assertEqual([page["next_revision"] for page in pages], [item["revision"] for item in states])
        self.assertEqual([item["entity_type"] for item in pages[0]["states"]], ["user", "role"])
        self.assertEqual(result["downloaded"], 2)
        self.assertEqual(self.client_b.query(BusinessSyncPeer).one().pulled_revision, states[-1]["revision"])
        self.assertEqual(self.client_b.query(User).one().role_id, self.client_b.query(Role).one().id)

    def _seed_full_business_graph(self):
        db = self.server
        role = Role(name="工程师", description="终端工程师", status=1, data_scope="all")
        db.add(role)
        db.flush()
        menu = Menu(name="部署", path="/burning", icon="tool", sort_order=1, is_hidden=False)
        db.add(menu)
        db.flush()
        permission = Permission(
            name="创建任务", code="task:add", type="button", menu_id=menu.id
        )
        db.add(permission)
        db.flush()
        db.add(RolePermission(role_id=role.id, permission_id=permission.id))
        user = User(
            username="operator-a",
            display_name="操作员A",
            password_hash="bcrypt-hash-for-test",
            role_id=role.id,
            status=1,
            token_version=2,
        )
        db.add(user)
        db.flush()
        setting = RepositoryProjectSetting(
            project_key="proj_demo",
            codearts_config_json=json.dumps(
                {"enabled": True, "project_id": "demo", "username": "codearts-user", "password": "secret"}
            ),
            updated_by_user_id=user.id,
        )
        db.add(setting)
        db.add(
            RepositoryProjectMember(
                project_key="proj_demo",
                user_id=user.id,
                role="admin",
                permissions_json='["repository:sync"]',
                inviter_user_id=user.id,
                joined_at=datetime(2026, 8, 10, 9, 0, 0),
            )
        )
        product = Product(
            name="业务测试板",
            chip_type="ARM",
            chip_model="STM32F407",
            serial_number="BOARD-SYNC-001",
        )
        burner = Burner(
            name="测试烧录器",
            type="ST-LINK",
            sn="BURNER-SYNC-001",
            port="USB#PORT_1",
            host_type="remote",
            host_address="10.0.0.21",
            status=1,
            is_enabled=1,
        )
        script = Script(
            name="同步烧录脚本",
            type="python",
            task_type="board",
            content="print('sync')",
            status=1,
            is_system=0,
        )
        db.add_all([product, burner, script])
        db.flush()
        task = BurningTask(
            task_no="TASK-SYNC-001",
            created_by_user_id=user.id,
            software_name="firmware.bin",
            task_type="board",
            status=2,
            progress_percent=100,
            product_id=product.id,
            burner_id=burner.id,
            script_id=script.id,
            result="success",
        )
        db.add(task)
        db.add(
            Record(
                created_by_user_id=user.id,
                project_key="proj_demo",
                serial_number="BOARD-SYNC-001",
                software_name="firmware.bin",
                operator="operator-a",
                operation_time=datetime(2026, 8, 10, 10, 0, 0),
                result="success",
                type="burn",
                log_data="burn completed",
            )
        )
        session = ProtocolSession(
            created_by_user_id=user.id,
            task_no="TASK-SYNC-001",
            target="BOARD-SYNC-001",
            protocol="canfd",
            config_json='{"bitrate":500000}',
            status=2,
            tx_count=1,
            rx_count=1,
        )
        db.add(session)
        db.flush()
        db.add(
            ProtocolLog(
                session_id=session.id,
                protocol="canfd",
                timestamp=datetime(2026, 8, 10, 10, 1, 0),
                direction="Tx",
                frame_id="123",
                dlc=2,
                data="AA BB",
            )
        )
        db.add(ProtocolTest(target="BOARD-SYNC-001", address="COM3", data="01 02", result="success"))
        db.commit()

    def test_complete_business_graph_replicates_to_two_clients(self):
        self._seed_full_business_graph()
        uploaded, conflicts, failed = sync.publish_authoritative_changes(self.server)
        self.assertGreater(uploaded, 10)
        self.assertEqual((conflicts, failed), (0, 0))

        states = self._states(self.server)
        for client in (self.client_a, self.client_b):
            applied, errors = sync.apply_canonical_states(client, states)
            client.commit()
            self.assertGreater(applied, 10)
            self.assertEqual(errors, [])
            user = client.query(User).filter(User.username == "operator-a").one()
            task = client.query(BurningTask).filter(BurningTask.task_no == "TASK-SYNC-001").one()
            self.assertEqual(task.created_by_user_id, user.id)
            self.assertEqual(client.query(Product).filter(Product.id == task.product_id).one().serial_number, "BOARD-SYNC-001")
            self.assertEqual(client.query(Burner).filter(Burner.id == task.burner_id).one().sn, "BURNER-SYNC-001")
            self.assertEqual(client.query(Script).filter(Script.id == task.script_id).one().name, "同步烧录脚本")
            self.assertEqual(client.query(ProtocolLog).count(), 1)
            config = json.loads(client.query(RepositoryProjectSetting).one().codearts_config_json)
            self.assertEqual(config["username"], "codearts-user")
            self.assertEqual(config["password"], "secret")

    def test_offline_change_reaches_server_then_other_client(self):
        self._seed_full_business_graph()
        sync.publish_authoritative_changes(self.server)
        states = self._states(self.server)
        sync.apply_canonical_states(self.client_a, states)
        sync.apply_canonical_states(self.client_b, states)
        self.client_a.commit()
        self.client_b.commit()

        product_a = self.client_a.query(Product).filter(Product.serial_number == "BOARD-SYNC-001").one()
        product_a.usage_description = "客户端A离线补充"
        task_a = self.client_a.query(BurningTask).filter(BurningTask.task_no == "TASK-SYNC-001").one()
        task_a.result = "offline-reviewed"
        self.client_a.commit()

        with patch.object(sync, "get_repository_sync_node_id", return_value="client-a"):
            sync.capture_local_business_changes(self.client_a)
        changes = [
            sync.change_wire_payload(row)
            for row in self.client_a.query(BusinessSyncChange)
            .filter(BusinessSyncChange.status == "pending")
            .order_by(BusinessSyncChange.id.asc())
            .all()
        ]
        results = sync.apply_changes_to_authority(self.server, origin_node_id="client-a", changes=changes)
        canonical = [result["canonical"] for result in results if result.get("canonical")]
        applied, errors = sync.apply_canonical_states(self.server, canonical)
        self.server.commit()
        self.assertGreaterEqual(applied, 2)
        self.assertEqual(errors, [])

        new_states = [state for state in self._states(self.server) if state["revision"] > len(states)]
        applied_b, errors_b = sync.apply_canonical_states(self.client_b, new_states)
        self.client_b.commit()
        self.assertGreaterEqual(applied_b, 2)
        self.assertEqual(errors_b, [])
        self.assertEqual(
            self.client_b.query(Product).filter(Product.serial_number == "BOARD-SYNC-001").one().usage_description,
            "客户端A离线补充",
        )
        self.assertEqual(
            self.client_b.query(BurningTask).filter(BurningTask.task_no == "TASK-SYNC-001").one().result,
            "offline-reviewed",
        )

    def test_role_permission_grant_revoke_and_regrant_reaches_other_client(self):
        self.server.add_all([
            Role(name="delegated", data_scope="self"),
            Permission(name="scan", code="burner:scan", type="button"),
        ])
        self.server.commit()
        sync.publish_authoritative_changes(self.server)
        for client in (self.client_a, self.client_b):
            _, errors = sync.apply_canonical_states(client, self._states(self.server))
            self.assertEqual(errors, [])
            client.commit()

        origin = self.client_a
        role = origin.query(Role).one()
        permission = origin.query(Permission).one()
        seen_local_ids = []
        for granted in (True, False, True):
            replace_role_permissions(origin, role.id, [permission.id] if granted else [])
            origin.commit()
            if granted:
                seen_local_ids.append(origin.query(RolePermission).one().id)
                replace_role_permissions(origin, role.id, [permission.id])
                origin.commit()
                self.assertEqual(origin.query(RolePermission).one().id, seen_local_ids[-1])
            with patch.object(sync, "get_repository_sync_node_id", return_value="client-a"):
                sync.capture_local_business_changes(origin)
            pending = origin.query(BusinessSyncChange).filter_by(status="pending").all()
            changes = [sync.change_wire_payload(change) for change in pending]
            self.assertEqual(len(changes), 1)
            results = sync.apply_changes_to_authority(self.server, origin_node_id="client-a", changes=changes)
            states = [result["canonical"] for result in results if result.get("canonical")]
            self.assertEqual(len(states), 1)
            for client in (self.server, self.client_b):
                _, errors = sync.apply_canonical_states(client, states)
                self.assertEqual(errors, [])
                client.commit()
                self.assertEqual(client.query(RolePermission).count(), int(granted))
            self.assertEqual(sync.mark_push_results(origin, results), (1, 0, 0))
            origin.commit()
        self.assertGreater(seen_local_ids[1], seen_local_ids[0])

    def _assert_offline_role_permission_regrant(self, already_granted):
        role = Role(name="delegated", data_scope="self")
        permission = Permission(name="scan", code="burner:scan", type="button")
        self.server.add_all([role, permission])
        self.server.commit()
        if already_granted:
            replace_role_permissions(self.server, role.id, [permission.id])
            self.server.commit()
        sync.publish_authoritative_changes(self.server)
        for client in (self.client_a, self.client_b):
            _, errors = sync.apply_canonical_states(client, self._states(self.server))
            self.assertEqual(errors, [])
            client.commit()
        baseline = sync.current_server_revision(self.server)

        origin = self.client_a
        role = origin.query(Role).one()
        permission = origin.query(Permission).one()
        transitions = (False, True) if already_granted else (True, False, True)
        for granted in transitions:
            replace_role_permissions(origin, role.id, [permission.id] if granted else [])
            origin.commit()
            with patch.object(sync, "get_repository_sync_node_id", return_value="client-a"):
                self.assertEqual(sync.capture_local_business_changes(origin), 1)

        previous_revision = baseline if already_granted else 0
        for granted in transitions:
            batch = sync.pending_business_batch(origin, 500)
            self.assertEqual(len(batch), 1)
            change = sync.change_wire_payload(batch[0])
            self.assertEqual(change["base_revision"], previous_revision)
            self.assertEqual(change["operation"], "upsert" if granted else "delete")
            result = sync.apply_changes_to_authority(self.server, origin_node_id="client-a", changes=[change])
            self.assertEqual(result[0]["outcome"], "applied")
            _, errors = sync.apply_canonical_states(self.server, [result[0]["canonical"]])
            self.assertEqual(errors, [])
            self.server.commit()

            # Simulate a lost response and retry the exact request.
            receipt = sync.apply_changes_to_authority(self.server, origin_node_id="client-a", changes=[change])
            self.assertEqual(receipt[0]["outcome"], "already_applied")
            self.assertEqual(sync.mark_push_results(origin, receipt), (1, 0, 0))
            origin.commit()
            previous_revision = receipt[0]["server_revision"]

        self.assertEqual(sync.pending_business_batch(origin, 500), [])
        states = [state for state in self._states(self.server) if state["revision"] > baseline]
        _, errors = sync.apply_canonical_states(self.client_b, states)
        self.assertEqual(errors, [])
        self.client_b.commit()
        for client in (self.server, self.client_a, self.client_b):
            self.assertEqual(client.query(RolePermission).count(), 1)

    def test_offline_revoke_regrant_of_existing_role_permission(self):
        self._assert_offline_role_permission_regrant(already_granted=True)

    def test_offline_grant_revoke_and_identical_regrant_of_new_role_permission(self):
        self._assert_offline_role_permission_regrant(already_granted=False)

    def test_concurrent_offline_edit_is_resolved_by_server_revision(self):
        self._seed_full_business_graph()
        sync.publish_authoritative_changes(self.server)
        baseline = self._states(self.server)
        for client in (self.client_a, self.client_b):
            sync.apply_canonical_states(client, baseline)
            client.commit()

        self.client_a.query(Product).filter(Product.serial_number == "BOARD-SYNC-001").one().config_description = "A版本"
        self.client_b.query(Product).filter(Product.serial_number == "BOARD-SYNC-001").one().config_description = "B版本"
        self.client_a.commit()
        self.client_b.commit()
        with patch.object(sync, "get_repository_sync_node_id", return_value="client-a"):
            sync.capture_local_business_changes(self.client_a)
        with patch.object(sync, "get_repository_sync_node_id", return_value="client-b"):
            sync.capture_local_business_changes(self.client_b)

        def pending(db):
            return [
                sync.change_wire_payload(row)
                for row in db.query(BusinessSyncChange)
                .filter(BusinessSyncChange.status == "pending", BusinessSyncChange.entity_type == "product")
                .all()
            ]

        result_a = sync.apply_changes_to_authority(self.server, origin_node_id="client-a", changes=pending(self.client_a))
        sync.apply_canonical_states(self.server, [item["canonical"] for item in result_a])
        self.server.commit()
        result_b = sync.apply_changes_to_authority(self.server, origin_node_id="client-b", changes=pending(self.client_b))
        self.assertEqual(result_b[0]["outcome"], "conflict_server_wins")
        self.assertEqual(result_b[0]["canonical"]["payload"]["fields"]["config_description"], "A版本")

    def test_parent_child_deletes_are_applied_in_foreign_key_safe_order(self):
        self._seed_full_business_graph()
        sync.publish_authoritative_changes(self.server)
        sync.apply_canonical_states(self.client_a, self._states(self.server))
        self.client_a.commit()

        session = self.client_a.query(ProtocolSession).one()
        self.client_a.query(ProtocolLog).filter(ProtocolLog.session_id == session.id).delete()
        self.client_a.delete(session)
        self.client_a.commit()
        with patch.object(sync, "get_repository_sync_node_id", return_value="client-a"):
            sync.capture_local_business_changes(self.client_a)
        changes = [
            sync.change_wire_payload(row)
            for row in self.client_a.query(BusinessSyncChange)
            .filter(
                BusinessSyncChange.status == "pending",
                BusinessSyncChange.entity_type.in_(["protocol_session", "protocol_log"]),
            )
            .all()
        ]
        results = sync.apply_changes_to_authority(self.server, origin_node_id="client-a", changes=changes)
        canonical = [item["canonical"] for item in results if item.get("canonical")]
        _, errors = sync.apply_canonical_states(self.server, canonical)
        self.server.commit()
        self.assertEqual(errors, [])
        self.assertEqual(self.server.query(ProtocolLog).count(), 0)
        self.assertEqual(self.server.query(ProtocolSession).count(), 0)

    def test_unchanged_large_task_capture_uses_bounded_selects(self):
        role = Role(name="性能测试角色", status=1, data_scope="all")
        product = Product(name="性能测试板", chip_type="ARM", serial_number="PERF-BOARD")
        burner = Burner(name="性能测试烧录器", type="ST-LINK", sn="PERF-BURNER")
        script = Script(name="性能测试脚本", type="python", content="print('ok')")
        self.server.add_all([role, product, burner, script])
        self.server.flush()
        user = User(username="perf-user", password_hash="unused", role_id=role.id, status=1)
        self.server.add(user)
        self.server.flush()
        self.server.add_all(
            [
                BurningTask(
                    task_no=f"PERF-{index:04d}",
                    created_by_user_id=user.id,
                    software_name=f"firmware-{index}.bin",
                    status=2,
                    product_id=product.id,
                    burner_id=burner.id,
                    script_id=script.id,
                )
                for index in range(120)
            ]
        )
        self.server.commit()
        sync.capture_local_business_changes(self.server)

        statements = []

        def capture_statement(_connection, _cursor, statement, _parameters, _context, _executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        event.listen(self.engines[0], "before_cursor_execute", capture_statement)
        try:
            created = sync.capture_local_business_changes(self.server)
        finally:
            event.remove(self.engines[0], "before_cursor_execute", capture_statement)

        self.assertEqual(created, 0)
        self.assertLessEqual(len(statements), 24)


if __name__ == "__main__":
    unittest.main()
