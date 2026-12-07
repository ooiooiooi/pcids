import asyncio
import json
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.models import Base, Repository, RepositorySyncChange, User
from backend.models.log import Record
from backend.models.repository import RepositoryProjectSetting
from backend.models.task import BurningTask
from backend.routers.repositories import (
    _apply_project_auto_sync_entry_to_local,
    _canonical_repository_sync_payload,
    _filter_repositories_for_active_codearts_mode,
    _list_codearts_project_files,
    repository_to_dict,
    set_codearts_config,
    sync_codearts_project,
)


class RepositoryCodeartsSyncTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )
        self.db = self.SessionLocal()
        self.user = User(username="admin", password_hash="x", status=1)
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(bind=self.engine)
        self.engine.dispose()

    def test_refresh_updates_an_existing_artifact_when_only_its_remote_version_changes(self):
        project_id = "version-project"
        project_key = f"proj_{project_id}"
        checksum = "b" * 64
        artifact = Repository(
            name="firmware.bin", project_key=project_key, created_by_user_id=self.user.id,
            source_type="codearts_sync", remote_repo_id="version-repo", display_path="/firmware.bin",
            version="1.0.0", sha256=checksum, file_detail_json=json.dumps({"version": "1.0.0"}),
        )
        self.db.add_all([
            artifact,
            RepositoryProjectSetting(project_key=project_key, updated_by_user_id=self.user.id, codearts_config_json=json.dumps({
                "project_id": project_id, "region": "cn-east-3", "enabled": True,
                "domain_name": "tenant", "username": "demo-user", "password": "demo-password",
            })),
        ])
        self.db.commit()
        original_id = artifact.id
        tree_file = {
            "name": artifact.name, "display_path": artifact.display_path, "remote_repo_id": artifact.remote_repo_id,
            "version": "1.0.0", "download_uri": "https://example.test/firmware.bin",
            "file_detail": {"version": "1.0.0", "sha256": checksum},
        }

        with (
            patch("backend.routers.repositories.ensure_schema"),
            patch("backend.routers.repositories._get_iam_token", return_value="token"),
            patch("backend.routers.repositories._get_codearts_project_list", return_value=[{"project_id": project_id}]),
            patch("backend.routers.repositories._list_codearts_project_files", return_value=[tree_file]),
            patch("backend.routers.repositories._get_codearts_file_info", return_value={"build_version": "2.0.0", "sha256": checksum}) as details,
            patch("backend.routers.repositories._list_running_tasks_for_project", return_value=[]),
        ):
            result = asyncio.run(sync_codearts_project({"project_id": project_id, "full_refresh": True}, self.db, self.user, None))

        self.assertEqual(result["code"], 0)
        details.assert_called_once()
        visible = repository_to_dict(self.db.query(Repository).one())
        self.assertEqual(visible["id"], original_id)
        self.assertEqual(visible["sha256"], checksum)
        self.assertEqual(visible["version"], "2.0.0")
        self.assertEqual(visible["file_detail"]["version"], "2.0.0")
        self.assertEqual(json.loads(self.db.query(RepositorySyncChange).one().payload_json)["version"], "2.0.0")

    def test_image_reference_checksum_is_only_from_remote_metadata_and_replicates(self):
        project_id = "image-project"
        project_key = f"proj_{project_id}"
        checksum = "c" * 64
        tree_file = {
            "name": "application.img", "display_path": "/application.img", "remote_repo_id": "image-repo",
            "download_uri": "https://example.test/application.img",
        }
        self.db.add(RepositoryProjectSetting(
            project_key=project_key, updated_by_user_id=self.user.id, codearts_config_json=json.dumps({
                "project_id": project_id, "region": "cn-east-3", "enabled": True,
                "domain_name": "tenant", "username": "demo-user", "password": "demo-password",
            }),
        ))
        self.db.commit()

        with (
            patch("backend.routers.repositories.ensure_schema"),
            patch("backend.routers.repositories._get_iam_token", return_value="token"),
            patch("backend.routers.repositories._get_codearts_project_list", return_value=[{"project_id": project_id}]),
            patch("backend.routers.repositories._list_codearts_project_files", return_value=[tree_file]),
            patch("backend.routers.repositories._get_codearts_file_info") as details,
        ):
            for remote_reference in (checksum.upper(), None):
                details.return_value = {"sha256": remote_reference} if remote_reference else {}
                result = asyncio.run(sync_codearts_project({"project_id": project_id}, self.db, self.user, None))
                self.assertEqual(result["code"], 0)
                row = self.db.query(Repository).filter_by(project_key=project_key).one()
                self.assertEqual(row.sha256, checksum)
                expected = checksum if remote_reference else None
                self.assertEqual(json.loads(row.file_detail_json).get("repository_reference_sha256"), expected)

                change = self.db.query(RepositorySyncChange).order_by(RepositorySyncChange.id.desc()).first()
                entry = _canonical_repository_sync_payload(
                    json.loads(change.payload_json), project_key=project_key, sync_uuid=row.sync_uuid,
                )
                self.assertEqual(entry["repository_reference_sha256"], expected)
                replica_project = "proj_replica"
                existing = {r.sync_uuid: r for r in self.db.query(Repository).filter_by(project_key=replica_project)}
                self.assertEqual(_apply_project_auto_sync_entry_to_local(
                    self.db, project_key=replica_project, sync_uuid=row.sync_uuid, entry=entry,
                    fallback_user_id=self.user.id, existing_by_sync_uuid=existing,
                ), 1)
                self.db.commit()
                replica = self.db.query(Repository).filter_by(project_key=replica_project).one()
                self.assertEqual(json.loads(replica.file_detail_json).get("repository_reference_sha256"), expected)

    def test_full_refresh_keeps_sync_working_when_local_cleanup_fails(self):
        project_id = "project-1"
        project_key = f"proj_{project_id}"
        self.db.add(
            RepositoryProjectSetting(
                project_key=project_key,
                updated_by_user_id=self.user.id,
                codearts_config_json=json.dumps(
                    {
                        "enabled": True,
                        "domain_name": "tenant",
                        "username": "demo-user",
                        "password": "demo-password",
                        "region": "cn-east-3",
                        "tenant_id": "tenant-id",
                        "project_id": project_id,
                        "base_url": "https://cloudartifacts-ext.{region}.myhuaweicloud.com",
                        "repo_ids": [],
                    },
                    ensure_ascii=False,
                ),
            )
        )
        self.db.add(
            Repository(
                name="old.bin",
                project_key=project_key,
                created_by_user_id=self.user.id,
                source_type="codearts_sync",
                file_url="D:/workspace/pcids/uploads/repositories/bad.pcenc",
                download_uri="https://example.com/download/old.bin",
                display_path="/old.bin",
            )
        )
        self.db.commit()

        with (
            patch("backend.routers.repositories.ensure_schema"),
            patch("backend.routers.repositories._get_iam_token", return_value="token"),
            patch(
                "backend.routers.repositories._get_codearts_project_list",
                return_value=[{"project_id": project_id, "name": "Demo Project", "repo_name": "demo-repo"}],
            ),
            patch("backend.routers.repositories._list_codearts_project_files", return_value=[]),
            patch("backend.routers.repositories._ensure_project_member_seed"),
            patch("backend.routers.repositories._list_running_tasks_for_project", return_value=[]),
            patch("backend.routers.repositories._remove_repository_local_file", side_effect=RuntimeError("cleanup failed")),
        ):
            result = asyncio.run(
                sync_codearts_project(
                    {"project_id": project_id, "full_refresh": True},
                    self.db,
                    self.user,
                    None,
                )
            )

        self.assertEqual(result["code"], 0)
        remaining = (
            self.db.query(Repository)
            .filter(
                Repository.project_key == project_key,
                Repository.created_by_user_id == self.user.id,
                Repository.source_type == "codearts_sync",
            )
            .count()
        )
        self.assertEqual(remaining, 0)
        changes = self.db.query(RepositorySyncChange).filter(
            RepositorySyncChange.project_key == project_key
        ).all()
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].change_type, "delete_server")
        self.assertEqual(changes[0].source, "codearts_sync")

    def test_full_refresh_does_not_delete_local_file_when_commit_fails(self):
        project_id = "project-commit-failure"
        project_key = f"proj_{project_id}"
        self.db.add(
            RepositoryProjectSetting(
                project_key=project_key,
                updated_by_user_id=self.user.id,
                codearts_config_json=json.dumps(
                    {
                        "enabled": True,
                        "domain_name": "tenant",
                        "username": "demo-user",
                        "password": "demo-password",
                        "region": "cn-east-3",
                        "project_id": project_id,
                        "repo_ids": [],
                    },
                    ensure_ascii=False,
                ),
            )
        )
        old_repo = Repository(
            name="old.bin",
            project_key=project_key,
            created_by_user_id=self.user.id,
            source_type="codearts_sync",
            file_url="D:/workspace/pcids/uploads/repositories/old.pcenc",
            download_uri="https://example.com/download/old.bin",
            display_path="/old.bin",
        )
        self.db.add(old_repo)
        self.db.commit()
        self.db.refresh(old_repo)
        old_repo_id = old_repo.id

        real_commit = self.db.commit
        commit_count = 0

        def fail_final_commit():
            nonlocal commit_count
            commit_count += 1
            if commit_count == 2:
                raise RuntimeError("simulated final commit failure")
            return real_commit()

        with (
            patch("backend.routers.repositories.ensure_schema"),
            patch("backend.routers.repositories._get_iam_token", return_value="token"),
            patch(
                "backend.routers.repositories._get_codearts_project_list",
                return_value=[
                    {
                        "project_id": project_id,
                        "name": "Demo Project",
                        "repo_name": "demo-repo",
                    }
                ],
            ),
            patch("backend.routers.repositories._list_codearts_project_files", return_value=[]),
            patch("backend.routers.repositories._ensure_project_member_seed"),
            patch("backend.routers.repositories._list_running_tasks_for_project", return_value=[]),
            patch("backend.routers.repositories._remove_repository_local_file") as remove_local,
            patch.object(self.db, "commit", side_effect=fail_final_commit),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated final commit failure"):
                asyncio.run(
                    sync_codearts_project(
                        {"project_id": project_id, "full_refresh": True},
                        self.db,
                        self.user,
                        None,
                    )
                )

        remove_local.assert_not_called()
        self.assertEqual(commit_count, 2)
        self.db.rollback()
        self.assertIsNotNone(
            self.db.query(Repository).filter(Repository.id == old_repo_id).first()
        )

    def test_full_refresh_detaches_historical_foreign_key_references_before_delete(self):
        project_id = "project-2"
        project_key = f"proj_{project_id}"
        self.db.add(
            RepositoryProjectSetting(
                project_key=project_key,
                updated_by_user_id=self.user.id,
                codearts_config_json=json.dumps(
                    {
                        "enabled": True,
                        "domain_name": "tenant",
                        "username": "demo-user",
                        "password": "demo-password",
                        "region": "cn-east-3",
                        "tenant_id": "tenant-id",
                        "project_id": project_id,
                        "base_url": "https://cloudartifacts-ext.{region}.myhuaweicloud.com",
                        "repo_ids": [],
                    },
                    ensure_ascii=False,
                ),
            )
        )
        repo = Repository(
            name="BOOT.bin",
            project_key=project_key,
            created_by_user_id=self.user.id,
            source_type="codearts_sync",
            download_uri="https://example.com/download/BOOT.bin",
            display_path="/BOOT.bin",
        )
        self.db.add(repo)
        self.db.commit()
        self.db.refresh(repo)

        self.db.add(
            BurningTask(
                created_by_user_id=self.user.id,
                repository_id=repo.id,
                software_name="BOOT.bin",
                task_type="board",
                status=3,
            )
        )
        self.db.add(
            Record(
                created_by_user_id=self.user.id,
                repository_id=repo.id,
                project_key=None,
                software_name="BOOT.bin",
                operation_time=datetime.now(),
                type="burn",
            )
        )
        self.db.commit()

        with (
            patch("backend.routers.repositories.ensure_schema"),
            patch("backend.routers.repositories._get_iam_token", return_value="token"),
            patch(
                "backend.routers.repositories._get_codearts_project_list",
                return_value=[{"project_id": project_id, "name": "Demo Project", "repo_name": "demo-repo"}],
            ),
            patch("backend.routers.repositories._list_codearts_project_files", return_value=[]),
            patch("backend.routers.repositories._ensure_project_member_seed"),
            patch("backend.routers.repositories._list_running_tasks_for_project", return_value=[]),
        ):
            result = asyncio.run(
                sync_codearts_project(
                    {"project_id": project_id, "full_refresh": True},
                    self.db,
                    self.user,
                    None,
                )
            )

        self.assertEqual(result["code"], 0)
        self.assertEqual(self.db.query(Repository).filter(Repository.id == repo.id).count(), 0)

        task = self.db.query(BurningTask).one()
        record = self.db.query(Record).one()
        self.assertIsNone(task.repository_id)
        self.assertIsNone(record.repository_id)
        self.assertEqual(record.project_key, project_key)

    def test_release_refresh_preserves_private_artifact_and_pending_task_reference(self):
        project_id = "project-mode-isolation"
        project_key = f"proj_{project_id}"
        setting = RepositoryProjectSetting(
            project_key=project_key,
            updated_by_user_id=self.user.id,
            codearts_config_json=json.dumps(
                {
                    "enabled": True,
                    "repository_mode": "release",
                    "domain_name": "tenant",
                    "username": "demo-user",
                    "password": "demo-password",
                    "region": "cn-east-3",
                    "project_id": project_id,
                    "base_url": "https://cloudartifacts-ext.{region}.myhuaweicloud.com",
                    "repo_ids": [],
                    "private_repo_id": "cn-east-3_0123456789abcdef0123456789abcdef_generic_0",
                },
                ensure_ascii=False,
            ),
        )
        private_repo = Repository(
            name="private.bin",
            project_key=project_key,
            created_by_user_id=self.user.id,
            source_type="codearts_sync",
            download_uri="https://private.example.com/private.bin",
            display_path="/private.bin",
            repo_detail_json=json.dumps({"repository_mode": "private"}),
        )
        self.db.add_all([setting, private_repo])
        self.db.commit()
        self.db.refresh(private_repo)
        task = BurningTask(
            created_by_user_id=self.user.id,
            repository_id=private_repo.id,
            software_name="private.bin",
            task_type="board",
            status=0,
        )
        self.db.add(task)
        self.db.commit()

        with (
            patch("backend.routers.repositories.ensure_schema"),
            patch("backend.routers.repositories._get_iam_token", return_value="token"),
            patch(
                "backend.routers.repositories._get_codearts_project_list",
                return_value=[{"project_id": project_id, "name": "Demo Project", "repo_name": "demo-repo"}],
            ),
            patch("backend.routers.repositories._list_codearts_project_files", return_value=[]),
            patch("backend.routers.repositories._ensure_project_member_seed"),
            patch("backend.routers.repositories._list_running_tasks_for_project", return_value=[]),
        ):
            result = asyncio.run(
                sync_codearts_project(
                    {"project_id": project_id, "full_refresh": True},
                    self.db,
                    self.user,
                    None,
                )
            )

        self.assertEqual(result["code"], 0)
        self.assertIsNotNone(self.db.query(Repository).filter(Repository.id == private_repo.id).first())
        self.db.refresh(task)
        self.assertEqual(task.repository_id, private_repo.id)

    def test_repository_visibility_follows_active_mode_without_deleting_other_mode(self):
        project_key = "proj_visible-mode"
        setting = RepositoryProjectSetting(
            project_key=project_key,
            codearts_config_json=json.dumps({"repository_mode": "release"}),
        )
        release_repo = Repository(
            name="release.bin",
            project_key=project_key,
            source_type="codearts_sync",
            repo_detail_json=json.dumps({"repository_mode": "release"}),
        )
        private_repo = Repository(
            name="private.bin",
            project_key=project_key,
            source_type="codearts_sync",
            repo_detail_json=json.dumps({"repository_mode": "private"}),
        )
        self.db.add_all([setting, release_repo, private_repo])
        self.db.commit()

        visible_release = _filter_repositories_for_active_codearts_mode(
            [release_repo, private_repo], self.db, self.user
        )
        self.assertEqual([repo.name for repo in visible_release], ["release.bin"])

        setting.codearts_config_json = json.dumps({"repository_mode": "private"})
        self.db.add(setting)
        self.db.commit()
        visible_private = _filter_repositories_for_active_codearts_mode(
            [release_repo, private_repo], self.db, self.user
        )
        self.assertEqual([repo.name for repo in visible_private], ["private.bin"])

    def test_legacy_repository_without_mode_remains_visible_in_private_mode(self):
        project_key = "proj_legacy-mode"
        setting = RepositoryProjectSetting(
            project_key=project_key,
            codearts_config_json=json.dumps({"repository_mode": "private"}),
        )
        legacy_repo = Repository(
            name="legacy.bin",
            project_key=project_key,
            source_type="codearts_sync",
            repo_detail_json=json.dumps({"project_name": "Legacy Project"}),
        )
        release_repo = Repository(
            name="release.bin",
            project_key=project_key,
            source_type="codearts_sync",
            repo_detail_json=json.dumps({"repository_mode": "release"}),
        )
        self.db.add_all([setting, legacy_repo, release_repo])
        self.db.commit()

        visible = _filter_repositories_for_active_codearts_mode(
            [legacy_repo, release_repo], self.db, self.user
        )

        self.assertEqual([repo.name for repo in visible], ["legacy.bin"])

    def test_web_refresh_uses_stable_path_identity_and_queues_data_sync(self):
        import tempfile
        local_copy = tempfile.NamedTemporaryFile(suffix=".pcenc")
        self.addCleanup(local_copy.close)
        local_copy.write(b"valid local copy")
        local_copy.flush()
        project_id = "web-project"
        project_key = f"proj_{project_id}"
        setting = RepositoryProjectSetting(
            project_key=project_key,
            updated_by_user_id=self.user.id,
            codearts_config_json=json.dumps(
                {
                    "enabled": True,
                    "repository_mode": "private",
                    "private_source": "web",
                    "domain_name": "tenant",
                    "username": "demo-user",
                    "password": "demo-password",
                    "region": "cn-cq-1",
                    "project_id": project_id,
                    "devops_url": "https://devops.example.com",
                },
                ensure_ascii=False,
            ),
        )
        repo = Repository(
            name="BOOT.bin",
            project_key=project_key,
            created_by_user_id=self.user.id,
            source_type="codearts_sync",
            remote_repo_id="web-private",
            display_path="/firmware/BOOT.bin",
            download_uri="https://devops.example.com/download?id=file&token=old",
            file_url=local_copy.name,
            file_detail_json=json.dumps({"local_exists": True, "local_path": local_copy.name}),
            repo_detail_json=json.dumps(
                {"repository_mode": "private", "private_source": "web"},
                ensure_ascii=False,
            ),
        )
        self.db.add_all([setting, repo])
        self.db.commit()
        self.db.refresh(repo)
        original_id = repo.id

        web_files = [
            {
                "project_id": project_id,
                "project_name": "Web Project",
                "remote_repo_id": "web-private",
                "name": "BOOT.bin",
                "display_path": "/firmware/BOOT.bin",
                "download_uri": "https://devops.example.com/download?id=file&token=new",
                "repo_detail": {
                    "project_name": "Web Project",
                    "repository_mode": "private",
                    "private_source": "web",
                },
                "file_detail": {"size": 12, "metadata": {"versionNo": "2026.07.30"}},
            }
        ]

        with (
            patch("backend.routers.repositories.ensure_schema"),
            patch(
                "backend.routers.repositories._list_codearts_web_private_files",
                return_value=(
                    web_files,
                    {
                        "summary": {"snapshotComplete": True},
                        "request_records": [],
                        "folders": [],
                        "remote_project": {
                            "id": project_id,
                            "name": "远端真实项目",
                            "source": "files_list_project",
                        },
                    },
                ),
            ),
            patch("backend.routers.repositories._list_running_tasks_for_project", return_value=[]),
        ):
            result = asyncio.run(
                sync_codearts_project(
                    {"project_id": project_id, "full_refresh": True},
                    self.db,
                    self.user,
                    None,
                )
            )

        self.assertEqual(result["code"], 0)
        rows = self.db.query(Repository).filter(Repository.project_key == project_key).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].id, original_id)
        self.assertEqual(rows[0].file_url, local_copy.name)
        self.assertIn("token=new", rows[0].download_uri)
        self.assertEqual(rows[0].version, "2026.07.30")
        self.assertEqual(json.loads(rows[0].repo_detail_json)["project_name"], "远端真实项目")
        stored_config = json.loads(
            self.db.query(RepositoryProjectSetting)
            .filter(RepositoryProjectSetting.project_key == project_key)
            .one()
            .codearts_config_json
        )
        self.assertEqual(stored_config["project_name"], "远端真实项目")
        self.assertNotIn("devops_url", stored_config)
        self.assertEqual(result["data"]["project_name"], "远端真实项目")
        changes = self.db.query(RepositorySyncChange).filter(
            RepositorySyncChange.project_key == project_key
        ).all()
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].change_type, "upsert")
        self.assertEqual(changes[0].source, "codearts_sync")

    def test_web_unconfirmed_snapshot_blocks_full_refresh_but_allows_incremental_sync(self):
        project_id = "partial-web-project"
        project_key = f"proj_{project_id}"
        setting = RepositoryProjectSetting(
            project_key=project_key,
            updated_by_user_id=self.user.id,
            codearts_config_json=json.dumps(
                {
                    "enabled": True,
                    "repository_mode": "private",
                    "private_source": "web",
                    "domain_name": "tenant",
                    "username": "demo-user",
                    "password": "demo-password",
                    "region": "cn-cq-1",
                    "project_id": project_id,
                    "devops_url": "https://devops.example.com",
                },
                ensure_ascii=False,
            ),
        )
        old_repo = Repository(
            name="old.bin",
            project_key=project_key,
            created_by_user_id=self.user.id,
            source_type="codearts_sync",
            remote_repo_id="web-private",
            display_path="/old/old.bin",
            download_uri="https://devops.example.com/download?id=old",
            repo_detail_json=json.dumps(
                {"repository_mode": "private", "private_source": "web"},
                ensure_ascii=False,
            ),
        )
        self.db.add_all([setting, old_repo])
        self.db.commit()
        self.db.refresh(old_repo)
        old_repo_id = old_repo.id

        partial_files = [
            {
                "project_id": project_id,
                "project_name": "Partial Project",
                "remote_repo_id": "web-private",
                "name": "new.bin",
                "display_path": "/selected-folder/new.bin",
                "download_uri": "https://devops.example.com/download?id=new",
                "repo_detail": {
                    "project_name": "Partial Project",
                    "repository_mode": "private",
                    "private_source": "web",
                },
                "file_detail": {"size": 10},
            }
        ]

        with (
            patch("backend.routers.repositories.ensure_schema"),
            patch(
                "backend.routers.repositories._list_codearts_web_private_files",
                return_value=(
                    partial_files,
                    {
                        "summary": {"directoryErrors": [], "detailErrors": []},
                        "request_records": [],
                        "folders": [],
                        "remote_project": {
                            "id": project_id,
                            "name": "Partial Project",
                            "source": "page_breadcrumb",
                        },
                    },
                ),
            ),
        ):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(
                    sync_codearts_project(
                        {"project_id": project_id, "full_refresh": True},
                        self.db,
                        self.user,
                        None,
                    )
                )
            rows_after_rejection = (
                self.db.query(Repository)
                .filter(Repository.project_key == project_key)
                .all()
            )
            self.assertEqual([row.id for row in rows_after_rejection], [old_repo_id])
            self.assertEqual(
                self.db.query(RepositorySyncChange)
                .filter(RepositorySyncChange.project_key == project_key)
                .count(),
                0,
            )
            incremental_result = asyncio.run(
                sync_codearts_project(
                    {"project_id": project_id, "full_refresh": False},
                    self.db,
                    self.user,
                    None,
                )
            )

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("已保留原有仓库数据", raised.exception.detail)
        self.assertEqual(incremental_result["code"], 0)
        rows = (
            self.db.query(Repository)
            .filter(Repository.project_key == project_key)
            .order_by(Repository.id)
            .all()
        )
        self.assertEqual([row.name for row in rows], ["old.bin", "new.bin"])
        self.assertEqual(rows[0].id, old_repo_id)
        self.assertEqual(
            self.db.query(RepositorySyncChange)
            .filter(RepositorySyncChange.project_key == project_key)
            .count(),
            1,
        )

    def test_project_create_cannot_silently_overwrite_existing_config(self):
        project_id = "existing-project"
        project_key = f"proj_{project_id}"
        self.db.add(
            RepositoryProjectSetting(
                project_key=project_key,
                updated_by_user_id=self.user.id,
                codearts_config_json=json.dumps(
                    {
                        "enabled": True,
                        "repository_mode": "private",
                        "private_source": "web",
                        "project_id": project_id,
                        "password": "saved-password",
                    },
                    ensure_ascii=False,
                ),
            )
        )
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(
                set_codearts_config(
                    {
                        "operation": "create",
                        "enabled": True,
                        "repository_mode": "private",
                        "private_source": "web",
                        "project_id": project_id,
                    },
                    self.db,
                    self.user,
                    None,
                )
            )

        self.assertEqual(raised.exception.status_code, 409)

    def test_project_create_replaces_hidden_delete_pending_setting(self):
        project_id = "recreate-project"
        project_key = f"proj_{project_id}"
        self.db.add(
            RepositoryProjectSetting(
                project_key=project_key,
                updated_by_user_id=self.user.id,
                codearts_config_json=json.dumps(
                    {
                        "enabled": True,
                        "project_id": project_id,
                        "_data_sync_project_delete_pending": True,
                    },
                    ensure_ascii=False,
                ),
            )
        )
        self.db.commit()

        result = asyncio.run(
            set_codearts_config(
                {
                    "operation": "create",
                    "enabled": True,
                    "repository_mode": "release",
                    "domain_name": "tenant",
                    "username": "user",
                    "password": "password",
                    "region": "cn-cq-1",
                    "project_id": project_id,
                    "project_name": "",
                },
                self.db,
                self.user,
                None,
            )
        )

        self.assertEqual(result["code"], 0)
        self.assertFalse(result["data"]["created"])
        self.assertTrue(result["data"]["replaced_deleted_project"])
        stored = json.loads(
            self.db.query(RepositoryProjectSetting)
            .filter(RepositoryProjectSetting.project_key == project_key)
            .one()
            .codearts_config_json
        )
        self.assertNotIn("_data_sync_project_delete_pending", stored)

    def test_project_edit_preserves_saved_password_when_form_leaves_it_blank(self):
        project_id = "editable-project"
        project_key = f"proj_{project_id}"
        self.db.add(
            RepositoryProjectSetting(
                project_key=project_key,
                updated_by_user_id=self.user.id,
                codearts_config_json=json.dumps(
                    {
                        "enabled": True,
                        "repository_mode": "private",
                        "private_source": "web",
                        "domain_name": "tenant",
                        "username": "user",
                        "password": "saved-password",
                        "region": "cn-cq-1",
                        "project_id": project_id,
                        "project_name": "旧项目名称",
                        "devops_url": "https://old.example.com",
                    },
                    ensure_ascii=False,
                ),
            )
        )
        existing_repo = Repository(
            name="firmware.bin",
            project_key=project_key,
            created_by_user_id=self.user.id,
            source_type="codearts_sync",
            repo_detail_json=json.dumps(
                {
                    "name": "旧项目名称",
                    "project_name": "旧项目名称",
                    "repository_mode": "private",
                    "private_source": "web",
                },
                ensure_ascii=False,
            ),
        )
        self.db.add(existing_repo)
        self.db.commit()

        result = asyncio.run(
            set_codearts_config(
                {
                    "operation": "edit",
                    "enabled": True,
                    "repository_mode": "private",
                    "private_source": "web",
                    "domain_name": "tenant",
                    "username": "user",
                    "project_id": project_id,
                    "project_name": "修正后的项目名称",
                    "region": "cn-cq-1",
                    "devops_url": "https://new.example.com",
                },
                self.db,
                self.user,
                None,
            )
        )

        self.assertEqual(result["code"], 0)
        stored = json.loads(
            self.db.query(RepositoryProjectSetting)
            .filter(RepositoryProjectSetting.project_key == project_key)
            .one()
            .codearts_config_json
        )
        self.assertEqual(stored["password"], "saved-password")
        self.assertNotIn("devops_url", stored)
        self.assertEqual(stored["project_name"], "旧项目名称")
        self.db.refresh(existing_repo)
        renamed_detail = json.loads(existing_repo.repo_detail_json)
        self.assertEqual(renamed_detail["name"], "旧项目名称")
        self.assertEqual(renamed_detail["project_name"], "旧项目名称")

    def test_optional_project_name_uses_remote_name_and_preserves_explicit_names(self):
        for mode in ("release", "private"):
            for operation, submitted, expected in (
                ("create", "", "CodeArts 项目名称"),
                ("edit", "   ", "CodeArts 项目名称"),
                ("edit", " 自定义名称 ", "自定义名称"),
            ):
                with self.subTest(mode=mode, operation=operation, submitted=submitted):
                    project_id = f"{mode}-{operation}-project"
                    project_key = f"proj_{project_id}"
                    payload = {
                        "operation": operation,
                        "enabled": True,
                        "repository_mode": mode,
                        "domain_name": "tenant",
                        "username": "test",
                        "password": "test",
                        "region": "cn-cq-1",
                        "project_id": project_id,
                        "project_name": submitted,
                    }
                    if mode == "private":
                        payload["private_repo_id"] = "private-repo"
                    if not self.db.query(RepositoryProjectSetting).filter_by(project_key=project_key).first() and operation == "edit":
                        asyncio.run(set_codearts_config(
                            {**payload, "operation": "create", "project_name": "旧名称"},
                            self.db, self.user,
                        ))
                    asyncio.run(set_codearts_config(payload, self.db, self.user))
                    with (
                        patch("backend.routers.repositories.ensure_schema"),
                        patch("backend.routers.repositories._get_iam_token", return_value="token"),
                        patch("backend.routers.repositories._get_private_iam_token_context", return_value=("token", "tenant-id")),
                        patch("backend.routers.repositories._get_codearts_project_list", return_value=[
                            {"project_id": project_id, "name": "CodeArts 项目名称"},
                        ]),
                        patch("backend.routers.repositories._list_codearts_project_files", return_value=[]),
                        patch("backend.routers.repositories._get_codearts_private_repository_info", return_value={
                            "projectId": project_id, "projectName": "CodeArts 项目名称", "repositoryName": "私有仓库名",
                        }),
                        patch("backend.routers.repositories._list_codearts_private_repository_files", return_value=[]),
                    ):
                        result = asyncio.run(sync_codearts_project(
                            {"project_id": project_id, "full_refresh": True}, self.db, self.user,
                        ))
                    setting = self.db.query(RepositoryProjectSetting).filter_by(project_key=project_key).one()
                    assert result["data"]["project_name"] == expected
                    assert json.loads(setting.codearts_config_json)["project_name"].strip() == expected

class RepositoryCodeartsTreeApiMappingTests(unittest.TestCase):
    def test_list_project_files_recursively_uses_tree_api(self):
        project_info = {
            "project_id": "project-1",
            "name": "Demo Project",
            "repo_name": "tree-repo",
        }
        base_url = "https://artifact.example.com"

        with (
            patch("backend.routers.repositories._list_codearts_tree_children") as list_children,
        ):
            list_children.side_effect = [
                [{"id": "folder-1", "type": "folder", "name": "images"}],
                [{"id": "file-1", "type": "file", "name": "firmware.bin", "path": "/images", "size": 128,
                  "download_url": "/DevRepoServer/v1/files/download?file_id=file-1", "repo_name": "tree-repo"}],
            ]
            items = _list_codearts_project_files(base_url, "token", project_info)

        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(
            item["download_uri"],
            "/DevRepoServer/v1/files/download?file_id=file-1",
        )
        self.assertEqual(item["remote_repo_id"], "tree-repo")
        self.assertEqual(item["display_path"], "/images/firmware.bin")
        self.assertEqual(list_children.call_args_list[0].kwargs["parent_id"], None)
        self.assertEqual(list_children.call_args_list[1].kwargs["parent_id"], "folder-1")

    def test_list_project_files_deduplicates_tree_files(self):
        project_info = {
            "project_id": "project-1",
            "name": "Demo Project",
            "repo_name": "tree-repo",
        }
        base_url = "https://artifact.example.com"

        with (
            patch("backend.routers.repositories._list_codearts_tree_children", return_value=[
                {"id": "file-1", "type": "file", "name": "firmware.bin", "path": "/", "download_url": "same-url"},
                {"id": "file-2", "type": "file", "name": "firmware-copy.bin", "path": "/", "download_url": "same-url"},
            ]),
        ):
            items = _list_codearts_project_files(base_url, "token", project_info)

        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(
            item["download_uri"],
            "same-url",
        )
        self.assertEqual(item["name"], "firmware.bin")
        self.assertEqual(item["display_path"], "/firmware.bin")


if __name__ == "__main__":
    unittest.main()
