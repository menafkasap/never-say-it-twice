import helpers  # noqa: F401  (puts the plugin on sys.path)

import unittest

from nsit import globs, textsim


class Text(unittest.TestCase):
    def test_body_and_attribution(self):
        line = "- Use pnpm, never npm: the lockfile is pnpm-lock.yaml. (Maria via Menaf, 2026-12-10) [enforced]"
        self.assertEqual(textsim.strip_attribution(textsim.body(line)),
                         "Use pnpm, never npm: the lockfile is pnpm-lock.yaml.")
        self.assertEqual(textsim.body("1. [x] Do the thing"), "Do the thing")

    def test_duplicates_ignore_wording_but_not_polarity(self):
        self.assertTrue(textsim.is_duplicate("Never use npm here", "Do not use npm here."))
        self.assertTrue(textsim.is_duplicate("Store dates in UTC", "store dates in UTC."))
        self.assertFalse(textsim.is_duplicate("Use npm for installs", "Never use npm for installs"))
        self.assertFalse(textsim.is_duplicate("Run `make test`", "Run `make lint`"))

    def test_related(self):
        self.assertTrue(textsim.is_related("Tests use Jest (`npm test`)", "We use Vitest for tests now"))
        self.assertTrue(textsim.is_related("Never edit `src/generated/`", "Regenerate `src/generated/` with codegen"))
        self.assertFalse(textsim.is_related("Use pnpm, never npm", "Store and compare dates in UTC"))

    def test_anchors(self):
        found = textsim.anchors("Leave `src/pages/checkout/` alone; see docs/redesign.md and package.json")
        self.assertIn("src/pages/checkout", found)
        self.assertIn("docs/redesign.md", found)
        self.assertIn("package.json", found)

    def test_slug(self):
        self.assertEqual(textsim.slug("Use `pnpm`, never npm"), "use-pnpm-never-npm")
        self.assertEqual(textsim.slug("Use pnpm, never npm", ["use-pnpm-never-npm"]), "use-pnpm-never-npm-2")


class Globs(unittest.TestCase):
    def test_folder_and_extension_globs(self):
        self.assertTrue(globs.matches("src/**", "src/a/b.ts"))
        self.assertTrue(globs.matches("src/**", "src"))
        self.assertFalse(globs.matches("src/**", "lib/src/a.ts"))
        self.assertTrue(globs.matches("src/**/*.ts", "src/a.ts"))
        self.assertTrue(globs.matches("src/**/*.ts", "src/x/y/a.ts"))
        self.assertFalse(globs.matches("src/**/*.ts", "src/a.tsx"))
        self.assertTrue(globs.matches("src/**/*.{ts,tsx}", "src/a.tsx"))

    def test_bare_and_anchored_names(self):
        self.assertTrue(globs.matches("*.md", "README.md"))
        self.assertTrue(globs.matches("*.md", "docs/guide.md"))
        self.assertTrue(globs.matches("/README.md", "README.md"))
        self.assertFalse(globs.matches("/README.md", "docs/README.md"))
        self.assertTrue(globs.matches("./.env", ".env"))
        self.assertTrue(globs.matches(".claude/rules/*.md", ".claude/rules/a.md"))


if __name__ == "__main__":
    unittest.main()
