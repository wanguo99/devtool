"""One baseline per configuration, with strict validation of fields."""
from devtool_core.config.loader import load
from devtool_core.model import DevtoolError
from .test_selection import Workspace


class Profiles(Workspace):
    def test_invalid_include_and_toml(self):
        for source in ('include="other.toml"', 'include="../deploy/deploy-baseline.toml"',
                       'include="demo.toml"', 'include=["build-baseline.toml"]',
                       'include="build-baseline.toml"\ninclude="build-baseline.toml"',
                       '{"tasks":{}}'):
            self.build.write_text(source)
            with self.assertRaises(DevtoolError):
                load(self.root, self.build)

    def test_merge_fixed_values_once(self):
        digest = "example.invalid/image@sha256:" + "a" * 64
        base = self.build.with_name("build-baseline.toml")
        base.write_text(f"""[env]
IMAGE="{digest}"
[tasks.helper.source]
type="docker"
url="$IMAGE"
""")
        self.build.write_text("""include="build-baseline.toml"
[env]
ARCH="arm64"
[tasks.helper.source]
platform="linux/${ARCH}"
""")
        task = load(self.root, self.build).tasks["helper"]
        self.assertEqual(task.source.url, digest)
        self.assertEqual(task.source.platform, "linux/arm64")
        for extra in ('url="$IMAGE"', 'ref="main"'):
            self.build.write_text(self.build.read_text().split('platform=')[0] + 'platform="linux/arm64"\n' + extra)
            with self.assertRaises(DevtoolError):
                load(self.root, self.build)

    def test_duplicate_array_and_external_baseline(self):
        base = self.build.with_name("build-baseline.toml")
        base.write_text('[tasks.all.build]\ndependencies=["hello"]')
        with self.assertRaisesRegex(DevtoolError, "duplicate field"):
            load(self.root, self.build)
        base.rename(self.root / "external")
        base.symlink_to(self.root / "external")
        with self.assertRaises(DevtoolError):
            load(self.root, self.build)
