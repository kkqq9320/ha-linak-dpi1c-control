import ast
import unittest
from pathlib import Path

INIT_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "linak_dpi1c"
    / "__init__.py"
)


class LinakDpi1cLifecycleSourceTest(unittest.TestCase):
    def test_runtime_data_is_set_before_first_refresh(self) -> None:
        tree = ast.parse(INIT_PATH.read_text())
        setup = _async_function(tree, "async_setup_entry")

        runtime_data_index = _statement_index(
            setup,
            lambda stmt: (
                isinstance(stmt, ast.Assign)
                and any(
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "entry"
                    and target.attr == "runtime_data"
                    for target in stmt.targets
                )
            ),
        )
        first_refresh_line = _node_line(
            setup,
            lambda node: (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "async_config_entry_first_refresh"
            ),
        )

        self.assertLess(setup.body[runtime_data_index].lineno, first_refresh_line)

    def test_first_refresh_has_a_bounded_retryable_timeout(self) -> None:
        source = INIT_PATH.read_text()

        self.assertIn("asyncio.timeout(FIRST_REFRESH_TIMEOUT)", source)
        self.assertIn("raise ConfigEntryNotReady", source)
        self.assertNotIn("await coordinator.async_shutdown()", source)

    def test_unload_delegates_lifecycle_cleanup_to_config_entry(self) -> None:
        source = INIT_PATH.read_text()

        self.assertIn("async_unload_platforms(entry, PLATFORMS)", source)
        self.assertNotIn('getattr(entry, "runtime_data", None)', source)


def _async_function(tree: ast.Module, name: str) -> ast.AsyncFunctionDef:
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found")


def _statement_index(function: ast.AsyncFunctionDef, predicate) -> int:
    for index, statement in enumerate(function.body):
        if predicate(statement):
            return index
    raise AssertionError("statement not found")


def _node_line(function: ast.AsyncFunctionDef, predicate) -> int:
    for node in ast.walk(function):
        if predicate(node):
            return node.lineno
    raise AssertionError("node not found")


if __name__ == "__main__":
    unittest.main()
