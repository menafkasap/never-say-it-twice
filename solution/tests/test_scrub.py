from helpers import ProjectCase, fake  # noqa: F401  (helpers puts the plugin on sys.path)

import unittest

from nsit import scrub


class KnownFormats(unittest.TestCase):
    def test_token_formats_are_removed(self):
        for kind in ("anthropic", "github", "aws", "random"):
            secret = fake(kind)
            clean, found = scrub.scrub(f"use {secret} for the staging calls")
            self.assertNotIn(secret, clean, kind)
            self.assertIn(scrub.REDACTED, clean, kind)
            self.assertTrue(found, kind)

    def test_url_password_goes_user_and_host_stay(self):
        clean, _ = scrub.scrub("connect with " + fake("url"))
        self.assertNotIn("hunter2pass", clean)
        self.assertIn("postgres://admin:", clean)
        self.assertIn("@db.internal:5432/app", clean)

    def test_secret_assignments_lose_their_value(self):
        clean, _ = scrub.scrub("set API_KEY=" + "abc123XYZ987long" + " before starting")
        self.assertIn("API_KEY=" + scrub.REDACTED, clean)
        clean, _ = scrub.scrub("the db_password: " + "s3cretPassw0rd")
        self.assertNotIn("s3cretPassw0rd", clean)

    def test_placeholders_and_references_stay(self):
        for text in ("set API_KEY=${API_KEY} in CI", "token: <your-token>", "password=changeme"):
            clean, found = scrub.scrub(text)
            self.assertEqual(clean, text)
            self.assertEqual(found, [])

    def test_ordinary_instruction_text_is_left_alone(self):
        lines = [
            "Run unit tests with `pnpm test:unit`; `pnpm test` also needs Docker.",
            "Never edit files in `src/generated/` by hand; run `pnpm codegen` instead.",
            "Store and compare dates in UTC: reports compare data across time zones.",
            "Keep handleClick123ForTheButton and getUserAuthenticationToken2 names stable.",
            "Releases are tagged like Version_2024_12_10_release and v1.2.3.",
            "See docs/architecture/very-long-file-name-for-the-overview.md first.",
            "Use the development database on localhost:5432.",
            "Limit max_tokens: 4096 in the summarizer.",
        ]
        for line in lines:
            clean, found = scrub.scrub(line)
            self.assertEqual(clean, line, found)

    def test_private_key_block(self):
        header = "-----BEGIN " + "RSA PRIVATE KEY-----"
        footer = "-----END " + "RSA PRIVATE KEY-----"
        clean, _ = scrub.scrub(f"key: {header}\nMIIEow\n{footer} done")
        self.assertNotIn("MIIEow", clean)

    def test_mostly_secret(self):
        self.assertTrue(scrub.mostly_secret(fake("anthropic")))
        self.assertFalse(scrub.mostly_secret("use pnpm, never npm"))

    def test_scrub_tree(self):
        tree = {"a": ["ok", "key " + fake("github")], "b": {"c": 3}}
        clean, found = scrub.scrub_tree(tree)
        self.assertNotIn(fake("github"), str(clean))
        self.assertEqual(clean["b"], {"c": 3})
        self.assertTrue(found)


class EnvValues(ProjectCase):
    def test_env_values_are_hidden_but_examples_are_not_read(self):
        self.write(".env", "SECRET_TOKEN=tok-77-alpha-omega\nNODE_ENV=development\nPORT=3000\n"
                           "DB_PASSWORD='quoted pass 9'\nAPP_URL=http://localhost:3000\nSESSION_DRIVER=file\n")
        self.write(".envrc", "export DEPLOY_HOOK_ID=hook-5521-blue\n")
        self.write(".env.example", "SECRET_TOKEN=example-value-123\n")
        self.write("packages/api/.env.local", "export STRIPE_HOOK=whsec-abc-123-def\n")
        values = scrub.env_values(self.root)
        self.assertIn("tok-77-alpha-omega", values)
        self.assertIn("quoted pass 9", values)
        self.assertIn("whsec-abc-123-def", values)
        self.assertIn("http://localhost:3000", values)
        self.assertIn("hook-5521-blue", values)
        self.assertNotIn("file", values)
        self.assertNotIn("development", values)
        self.assertNotIn("3000", values)
        self.assertNotIn("example-value-123", values)

        clean, found = scrub.scrub("call it with tok-77-alpha-omega please", values)
        self.assertNotIn("tok-77-alpha-omega", clean)
        self.assertIn("a value from .env", found)

    def test_env_value_must_stand_alone(self):
        self.write(".env", "API_SECRET=test1234\n")
        values = scrub.env_values(self.root)
        clean, _ = scrub.scrub("run test12345 and test1234", values)
        self.assertEqual(clean, "run test12345 and " + scrub.REDACTED)


if __name__ == "__main__":
    unittest.main()
