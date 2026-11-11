"""Offline regression tests for document preservation and native Mermaid."""
from __future__ import annotations

import json
import sys
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from feishu_skill import md_parser, snapshot
from feishu_skill.ops.mermaid import mermaid
from feishu_skill.ops.write import RollbackTriggered, write


SOURCE = "flowchart LR\n  A --> B"
COMPONENT = "blk_631fefbbae02400430b8f9f4"


def text_block(bid, children=None):
    block = {"block_id": bid, "block_type": 2, "text": {"elements": []}}
    if children is not None:
        block["children"] = children
    return block


def native_block():
    return {
        "block_id": "real_mermaid",
        "block_type": 40,
        "add_ons": {
            "component_type_id": COMPONENT,
            "record": json.dumps({"data": SOURCE, "theme": "default", "view": "chart"}),
        },
    }


class MermaidTests(unittest.TestCase):
    def test_import_preserves_editable_source_without_external_requests(self):
        blocks = [
            {"block_id": "temp_doc", "block_type": 1, "children": ["diagram"]},
            {
                "block_id": "diagram", "block_type": 14,
                "code": {"elements": [{"text_run": {"content": SOURCE}}]},
            },
        ]
        stats = {"pending_images": [], "mermaids_converted": 0}
        with patch.object(md_parser, "_list_blocks", return_value=blocks), patch(
            "requests.sessions.Session.request", side_effect=AssertionError("unexpected network")
        ):
            top, descendants, result = md_parser._build_descendants(
                Mock(), "temp_doc", [], [SOURCE], [], stats, []
            )
        self.assertEqual(top, ["diagram"])
        self.assertEqual(descendants[0]["block_type"], 40)
        self.assertEqual(descendants[0]["add_ons"]["component_type_id"], COMPONENT)
        self.assertEqual(json.loads(descendants[0]["add_ons"]["record"])["data"], SOURCE)
        self.assertEqual(result["mermaids_converted"], 1)
        self.assertEqual(result["pending_images"], [])
        self.assertNotIn("_tmp_dir", result)

    def client(self, block=None):
        client = Mock()
        client.get.side_effect = [{"items": []}, {"block": block or native_block()}]
        client.post.return_value = {
            "block_id_relations": [{"temporary_block_id": "mermaid_new", "block_id": "real_mermaid"}]
        }
        return client

    def test_relation_id_is_refetched_and_verified(self):
        client = self.client()
        with patch("feishu_skill.url_resolve.resolve_to_docx", return_value="doc"):
            result = mermaid(client, "example", source=SOURCE)
        self.assertEqual(result["block_id"], "real_mermaid")
        self.assertTrue(result["verified"])
        self.assertTrue(client.get.call_args.args[0].endswith("/blocks/real_mermaid"))

    def test_wrong_component_fails_after_one_create(self):
        block = native_block()
        block["add_ons"]["component_type_id"] = "blk_mermaid"
        client = self.client(block)
        with patch("feishu_skill.url_resolve.resolve_to_docx", return_value="doc"):
            with self.assertRaisesRegex(RuntimeError, "readback did not match"):
                mermaid(client, "example", source=SOURCE)
        self.assertEqual(client.post.call_count, 1)

    def test_wrong_source_fails_readback(self):
        block = native_block()
        block["add_ons"]["record"] = json.dumps({"data": "other", "theme": "default", "view": "chart"})
        with patch("feishu_skill.url_resolve.resolve_to_docx", return_value="doc"):
            with self.assertRaisesRegex(RuntimeError, "readback did not match"):
                mermaid(self.client(block), "example", source=SOURCE)

    def test_missing_created_id_preserves_uncertainty(self):
        client = self.client()
        client.post.return_value = {}
        with patch("feishu_skill.url_resolve.resolve_to_docx", return_value="doc"):
            with self.assertRaisesRegex(RuntimeError, "creation may have succeeded"):
                mermaid(client, "example", source=SOURCE)
        self.assertEqual(client.post.call_count, 1)


class RestoreTests(unittest.TestCase):
    def restore_with(self, target):
        client = Mock()
        with patch("builtins.open", mock_open(read_data=json.dumps(target))), patch(
            "os.path.isfile", return_value=True
        ), patch.object(snapshot, "snapshot", return_value="safety.json"), patch.object(
            snapshot, "list_all_blocks", return_value=[
                {"block_id": "doc", "block_type": 1, "children": ["old"]}
            ]
        ):
            result = snapshot.restore(client, "doc", "example.json")
        return client, result

    def test_invalid_trees_never_reach_live_document(self):
        root = {"block_id": "doc", "block_type": 1, "children": ["a"]}
        cases = {
            "missing root": [],
            "missing child": [root],
            "duplicate id": [root, text_block("a"), text_block("a")],
            "cycle": [root, text_block("a", ["doc"])],
            "repeated child": [root, text_block("a", ["b", "b"]), text_block("b")],
            "orphan": [root, text_block("a"), text_block("orphan")],
            "bad children": [root, text_block("a", "not-a-list")],
        }
        for name, blocks in cases.items():
            with self.subTest(name=name):
                client = Mock()
                with patch("builtins.open", mock_open(read_data=json.dumps({"doc_id": "doc", "blocks": blocks}))), patch(
                    "os.path.isfile", return_value=True
                ), patch.object(snapshot, "snapshot") as safety, patch.object(snapshot, "list_all_blocks") as read:
                    with self.assertRaises(ValueError):
                        snapshot.restore(client, "doc", "example.json")
                safety.assert_not_called()
                read.assert_not_called()
                client.delete.assert_not_called()
                client.post.assert_not_called()

    def test_valid_tree_retains_child_order(self):
        client, result = self.restore_with({
            "doc_id": "doc", "blocks": [
                {"block_id": "doc", "block_type": 1, "children": ["a", "b"]},
                text_block("a", ["nested"]), text_block("nested"), text_block("b"),
            ]
        })
        body = client.post.call_args.kwargs["json"]
        self.assertEqual(body["children_id"], ["a", "b"])
        self.assertEqual([b["block_id"] for b in body["descendants"]], ["a", "nested", "b"])
        self.assertEqual(result["blocks_created"], 3)
        self.assertEqual(client.delete.call_count, 1)

    def test_empty_root_is_a_valid_empty_snapshot(self):
        client, result = self.restore_with({
            "doc_id": "doc", "blocks": [{"block_id": "doc", "block_type": 1, "children": []}]
        })
        self.assertEqual(result["blocks_created"], 0)
        client.post.assert_not_called()

    def test_oversized_subtree_fails_preflight(self):
        child_ids = [f"child{i}" for i in range(900)]
        target = {"doc_id": "doc", "blocks": [
            {"block_id": "doc", "block_type": 1, "children": ["a"]},
            text_block("a", child_ids), *[text_block(cid) for cid in child_ids],
        ]}
        with self.assertRaisesRegex(ValueError, "batch limit"):
            snapshot._prepare_restore(target, "doc")


class WriteTests(unittest.TestCase):
    @contextmanager
    def context(self, current=None):
        client = Mock()
        with ExitStack() as stack:
            stack.enter_context(patch("feishu_skill.url_resolve.resolve_to_docx", return_value="doc"))
            stack.enter_context(patch.object(snapshot, "snapshot", return_value="saved.json"))
            rollback = stack.enter_context(patch.object(snapshot, "restore"))
            stack.enter_context(patch.object(md_parser, "md_to_descendants", return_value=(
                ["new"], [text_block("new")], {"warnings": []}
            )))
            stack.enter_context(patch.object(md_parser, "delete_temp_doc"))
            stack.enter_context(patch("feishu_skill.ops.write._acquire_lock", return_value="lock"))
            stack.enter_context(patch("feishu_skill.ops.write._release_lock"))
            read = stack.enter_context(patch("feishu_skill.ops.write._list_root_children", return_value=current if current is not None else ["old"]))
            delete = stack.enter_context(patch("feishu_skill.ops.write._delete_children"))
            create = stack.enter_context(patch("feishu_skill.ops.write._post_descendants", return_value={}))
            yield client, rollback, read, delete, create

    def test_preflight_read_failure_never_rolls_back(self):
        with self.context() as (client, rollback, read, delete, create):
            read.side_effect = RuntimeError("read failed")
            with self.assertRaisesRegex(RuntimeError, "read failed"):
                write(client, "example", "example.md")
            rollback.assert_not_called()
            delete.assert_not_called()
            create.assert_not_called()

    def test_first_delete_failure_preserves_uncertainty(self):
        with self.context() as (client, rollback, read, delete, create):
            delete.side_effect = TimeoutError("timeout")
            with self.assertRaisesRegex(RuntimeError, "state may be uncertain"):
                write(client, "example", "example.md")
            rollback.assert_not_called()
            create.assert_not_called()

    def test_empty_doc_first_create_failure_does_not_restore(self):
        with self.context([]) as (client, rollback, read, delete, create):
            create.side_effect = TimeoutError("timeout")
            with self.assertRaisesRegex(RuntimeError, "state may be uncertain"):
                write(client, "example", "example.md")
            rollback.assert_not_called()
            delete.assert_not_called()

    def test_confirmed_delete_then_create_failure_rolls_back(self):
        with self.context() as (client, rollback, read, delete, create):
            create.side_effect = RuntimeError("create failed")
            with self.assertRaises(RollbackTriggered):
                write(client, "example", "example.md")
            rollback.assert_called_once_with(client, "doc", "saved.json")


if __name__ == "__main__":
    unittest.main()
