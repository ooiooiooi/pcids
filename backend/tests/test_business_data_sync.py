import json
import unittest
from datetime import datetime
from unittest.mock import patch

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.models import (
    Base,
    Burner,
    BurningTask,
    BusinessSyncChange,
    BusinessSyncState,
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
from backend.utils import business_data_sync as sync
from backend.utils.permission import replace_role_permissions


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
