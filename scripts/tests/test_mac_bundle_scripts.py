import ast
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
BUILD_APP = ROOT / "apps/mac/scripts/build-app.sh"


def module_files(module, search_paths):
    for directory in search_paths:
        path = directory.joinpath(*module.split(".")) if module else directory
        package = path / "__init__.py"
        if package.is_file():
            return {package}
        if module and path.with_suffix(".py").is_file():
            return {path.with_suffix(".py")}
    return set()


def imported_files(node, source, search_paths):
    if isinstance(node, ast.Import):
        return {path for alias in node.names for path in module_files(alias.name, search_paths)}
    if isinstance(node, ast.ImportFrom):
        if node.level:
            search_paths = [source.parents[node.level - 1]]
        module = node.module or ""
        files = module_files(module, search_paths)
        for alias in node.names:
            if alias.name != "*":
                child = ".".join(part for part in (module, alias.name) if part)
                files.update(module_files(child, search_paths))
        return files
    return set()


class MacBundleScriptTests(unittest.TestCase):
    def test_local_python_dependencies_are_bundled(self):
        build = BUILD_APP.read_text(encoding="utf-8")
        manifest = re.search(r"^SCRIPT_FILES=\(\n(.*?)^\)$", build, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(manifest, "SCRIPT_FILES is missing from build-app.sh")
        bundled = {SCRIPTS / name for name in shlex.split(manifest[1], comments=True)}
        self.assertTrue(bundled, "SCRIPT_FILES is empty")
        for source in sorted(bundled):
            self.assertTrue(source.is_file(), f"Missing script: {source.relative_to(SCRIPTS)}")

        local_files = sorted(SCRIPTS.rglob("*.py"))
        local_dirs = sorted({path.parent for path in local_files})
        # build-app.sh also copies the demo directory as a unit.
        bundled.update((SCRIPTS / "fleet-board/demo").rglob("*.py"))
        missing = set()
        for source in sorted(path for path in bundled if path.suffix == ".py"):
            # Some entry points add sibling directories (such as usage) to sys.path.
            search_paths = [source.parent, SCRIPTS, *local_dirs]
            tree = ast.parse(source.read_bytes(), filename=str(source))
            for node in ast.walk(tree):
                dependencies = imported_files(node, source, search_paths)
                # Literal script paths also cover modules loaded with spec_from_file_location.
                if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                        and node.value.endswith(".py")):
                    parts = Path(node.value).parts
                    dependencies.update(path for path in local_files if path.parts[-len(parts):] == parts)
                required = set(dependencies)
                for dependency in dependencies:
                    # Importing a submodule also runs every enclosing package initializer.
                    for directory in dependency.parents:
                        if directory == SCRIPTS:
                            break
                        initializer = directory / "__init__.py"
                        if initializer.is_file():
                            required.add(initializer)
                for path in required - bundled:
                    missing.add(f"{source.relative_to(SCRIPTS)}:{node.lineno} -> {path.relative_to(SCRIPTS)}")

        self.assertFalse(missing, "Missing from build-app.sh SCRIPT_FILES:\n" + "\n".join(sorted(missing)))

    def test_member_create_imports_are_bundled(self):
        """Load member_create through the board entry point using only bundled scripts."""
        build = BUILD_APP.read_text(encoding="utf-8")
        manifest = re.search(r"^SCRIPT_FILES=\(\n(.*?)^\)$", build, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(manifest, "SCRIPT_FILES is missing from build-app.sh")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resources = root / "Contents/Resources/scripts"
            for relative in shlex.split(manifest[1], comments=True):
                output = resources / relative
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SCRIPTS / relative, output)
            demo = "fleet-board/demo"
            shutil.copytree(SCRIPTS / demo, resources / demo, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
            env = {**os.environ, "HOME": directory, "FLEET_HOME": directory}
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(resources / "fleet-board/server.py"), "--help"],
                cwd=root, env=env, capture_output=True, text=True, timeout=15,
            )
            composer = subprocess.run(
                [sys.executable, "-I", "-B", str(resources / "composer-state.py"), "--tmux", "probe", "--cli", "zcode"],
                cwd=root, env=env, capture_output=True, text=True, timeout=2,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--port", result.stdout)
        self.assertEqual((composer.returncode, composer.stdout), (75, "UNAVAILABLE no-reader\n"), composer.stderr)

    def test_shell_directory_calls_are_bundled(self):
        # Import scanning misses python3 "$COMPOSER_DIR/file.py" and "$SCRIPT_DIR/file.py".
        build = BUILD_APP.read_text(encoding="utf-8")
        manifest = re.search(r"^SCRIPT_FILES=\(\n(.*?)^\)$", build, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(manifest, "SCRIPT_FILES is missing from build-app.sh")
        bundled = set(shlex.split(manifest[1], comments=True))
        shells = [SCRIPTS / name for name in bundled if name.endswith(".sh")]
        shells.extend(SCRIPTS.joinpath("fleet-board/demo").rglob("*.sh"))
        for copied in re.findall(r'cp\s+"\$MAC_DIR/scripts/([^"]+\.sh)"', build):
            shells.append(ROOT / "apps/mac/scripts" / copied)
        # COMPOSER_DIR is the lib directory. SCRIPT_DIR is the directory of the shell that sets it.
        call = re.compile(r'"\$(COMPOSER_DIR|SCRIPT_DIR)/([^"]+\.py)"')
        missing = set()
        for shell in shells:
            self.assertTrue(shell.is_file(), f"Missing packaged shell: {shell}")
            base = {"COMPOSER_DIR": SCRIPTS / "lib", "SCRIPT_DIR": shell.parent}
            for variable, relative in call.findall(shell.read_text(encoding="utf-8")):
                target = (base[variable] / relative).resolve()
                try:
                    listed = target.relative_to(SCRIPTS).as_posix()
                except ValueError:
                    missing.add(f"{shell.name}: ${variable}/{relative} leaves scripts/")
                    continue
                if listed not in bundled:
                    missing.add(f"{shell.relative_to(ROOT)}: ${variable}/{relative} -> {listed}")
        self.assertFalse(missing, "Shell calls missing from SCRIPT_FILES:\n" + "\n".join(sorted(missing)))

    def test_universal_steward_is_bundled_with_its_guide_and_channels(self):
        build = BUILD_APP.read_text(encoding="utf-8")
        manifest = re.search(r"^SCRIPT_FILES=\(\n(.*?)^\)$", build, re.MULTILINE | re.DOTALL)
        bundled = set(shlex.split(manifest[1], comments=True))
        for name in ("steward/universal_steward.py", "steward/_handoff_io.py", "fleet_features.py", "fleet_roster.py",
                     "tmux/session_binding.py", "send-to-tmux.sh", "send-to-session.sh",
                     "fleet-board/wezterm_backend.py", "usage/quota.py", "sessions/member_transcript.py", "sessions/handoff_target.py",
                     "steward/handoff_terminal.py", "steward/cursor_restart.py"):
            self.assertIn(name, bundled)
        for module in ("universal_steward.py", "_handoff_io.py"):
            steward = (SCRIPTS / "steward" / module).read_text(encoding="utf-8")
            # Every script and guide the steward names by path ships beside it in the bundle.
            for literal in re.findall(r'os\.path\.join\(SCRIPTS, "([^"]+)"\)', steward):
                self.assertIn(literal, bundled)
            for literal in re.findall(r'os\.path\.join\(HERE, "([^"]+)"\)', steward):
                self.assertIn("steward/" + literal, bundled)
                self.assertTrue((SCRIPTS / "steward" / literal).is_file())
            for sibling in re.findall(r"^from steward\.(\w+) import", steward, re.MULTILINE):
                self.assertIn("steward/" + sibling + ".py", bundled)
            for sibling in re.findall(r"^from steward import (\w+)", steward, re.MULTILINE):
                self.assertIn("steward/" + sibling + ".py", bundled)

    def test_install_script_is_packaged(self):
        build = BUILD_APP.read_text(encoding="utf-8")
        self.assertIn('cp "$MAC_DIR/scripts/install-app.sh"', build)
        self.assertIn('test -x "$RES_DIR/scripts/install-app.sh"', build)
