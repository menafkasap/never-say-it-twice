from helpers import ProjectCase, fake  # noqa: F401  (helpers puts the plugin on sys.path)

import unittest

from nsit import scrub

# Lines that once got through scrub() unchanged, each with the part that must not survive.
SAID = [
    ("The staging DB password is hunter2, use it for the seed script.", "hunter2"),
    ("Wifi password is CorrectHorseBatteryStaple", "CorrectHorseBatteryStaple"),
    ("the AWS secret is wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
    ("API token for staging: 8f2k9x7q4m1n6b3v", "8f2k9x7q4m1n6b3v"),
    # A line that names a secret loses every password-shaped word, not only the one after the name.
    ("admin login: root / Tr0ub4dor&3", "Tr0ub4dor&3"),
    ("The SMTP password, by the way, is Pa55word!2024", "Pa55word!2024"),
    ("Staging basic auth is demo/Spring2024!", "Spring2024!"),
    # The secret's name glued to a prefix, as env names often are.
    ("PGPASSWORD=Winter2024 psql -h db.internal app", "Winter2024"),
    ("export PGPASSWORD='Winter2024'", "Winter2024"),
    ("Set PGPASSWORD to Winter2024 before you run psql.", "Winter2024"),
    ("MYSQL_PWD=Winter2024 mysql -u root app", "Winter2024"),
]

# Ordinary rules, many of them about secrets, that must come out exactly as they went in.
ORDINARY = [
    "Connect with `PGPASSFILE=~/.pgpass psql app`, never with a password in the command.",
    "In the container `PWD=/app`; scripts may read `OLDPWD=/srv/app` too.",
    "Set `BYPASS_CACHE=1` to skip the cache, and `HOTKEY=F5` reloads the preview.",
    "Run unit tests with `pnpm test:unit`",
    "Store dates in UTC",
    "Run unit tests with `pnpm test:unit`; `pnpm test` also needs Docker.",
    "Never edit files in `src/generated/` by hand; run `pnpm codegen` instead.",
    "Store and compare dates in UTC: reports compare data across time zones.",
    "Keep handleClick123ForTheButton and getUserAuthenticationToken2 names stable.",
    "Name tests like itReturnsAnErrorIfIdIsMissing.",
    "Releases are tagged like Version_2024_12_10_release and v1.2.3.",
    "See docs/architecture/very-long-file-name-for-the-overview.md first.",
    "Imports go through `src/components/UserProfileCard/index.ts`.",
    "Controllers live in app/Http/Controllers/Auth/LoginController.",
    "Use the development database on localhost:5432.",
    "Docker images are pinned: use postgres:15-alpine.",
    "Limit max_tokens: 4096 in the summarizer.",
    "Set PASSWORD_MIN_LENGTH=12 and TOKEN_TTL=3600 in config.",
    "The API key is in .env; never paste it into code.",
    "The password is required for staging.",
    "The password is stored in 1Password, never in the repo.",
    "Passwords are hashed with bcrypt and salted.",
    "Passwords must be at least 12 characters.",
    "The password policy is strict: 12 characters, one symbol.",
    "Tokens expire after 15 minutes: refresh them with `auth.refresh()`.",
    "Tokens are JWTs signed with RS256.",
    "Tokens are cheap, don't over-optimize prompts.",
    "The token budget is 200k per request.",
    "The access token is short-lived; the refresh token is rotated on use.",
    "The JWT secret comes from `JWT_SECRET` in the environment.",
    "The secret manager is Doppler; the CLI is `doppler run --`.",
    "Credentials live in AWS Secrets Manager under `prod/db`.",
    "Credentials: ask Maria, she has the vault access.",
    "Secrets: never commit them, use 1Password.",
    "Our secret sauce is the cache layer, keep it simple.",
    "Use 1Password as the password manager.",
    "Use basic authentication only on the internal admin.",
    "Use the `passwordHash` column, never `password`.",
    "Set `password: string` in the User type, never log it.",
    "Ask for the deploy key in #ops, never paste it here.",
    "Rotate the deploy keys every 90 days.",
    "Pin the version to 1.2.3 until the upgrade lands.",
    "Run `docker run -u 1000:1000 app` for local builds.",
    "See https://docs.google.com/document/d/1aBcD3fGhIjKlMnOpQrStUvWxYz0123456789/edit for the design.",
    # They name a secret and hold digits or symbols, but no password-shaped word.
    "The auth service runs on localhost:8080.",
    "Auth tokens live in us-east-1, see JIRA-1234.",
    "Rotate keys with scripts/rotate-v2.sh every 90 days.",
    "The API key is only for claude-sonnet-4-5 calls.",
    "Login tests run on Node 20 with playwright@1.40.0.",
    "Password reset landed in a1b2c3d; see #auth-team.",
    "Keys are signed with HMAC-SHA256 and Ed25519.",
    "**Never** paste a token into `CLAUDE.md` or #general.",
    "Auth DB is postgres:15-alpine on port 5432.",
    "Credentials for the e2e suite come from the CI secret E2E_PASSWORD.",
    "Auth broke on 2024-12-10 at 14:30, see CVE-2021-44228.",
    "Login email comes from noreply@example.com.",
    "The auth module lives in src/v2/auth and src/v2/session.",
    "S3 keys follow the pattern uploads/2024/12/<id>.png.",
    "The 2FA secret is per user, stored by `TotpService.v2`.",
]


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
        for text, secret in [("the db_password: s3cretPassw0rd", "s3cretPassw0rd"),
                             ('"client_secret": "a9Fk2LmQ8zX4"', "a9Fk2LmQ8zX4"),
                             ("password: str = 'hunter2'", "hunter2"),
                             ("Run mysql --password hunter2 against staging", "hunter2"),
                             ("mysql -u root -phunter2 app", "hunter2"),
                             ("curl -u admin:hunter2 https://api.example.com/health", "hunter2")]:
            clean, found = scrub.scrub(text)
            self.assertNotIn(secret, clean, text)
            self.assertTrue(found, text)

    def test_placeholders_and_references_stay(self):
        for text in ("set API_KEY=${API_KEY} in CI", "token: <your-token>", "API_KEY=xxxx",
                     "token: process.env.API_TOKEN", "password: string"):
            clean, found = scrub.scrub(text)
            self.assertEqual(clean, text)
            self.assertEqual(found, [])

    def test_a_default_password_is_still_a_password(self):
        for text, secret in [("password=changeme", "changeme"), ("DB_PASSWORD=root", "root"),
                             ("The admin password is admin", "is admin"), ("The password is password", "is password")]:
            clean, _ = scrub.scrub(text)
            self.assertNotIn(secret, clean, text)

    def test_ordinary_instruction_text_is_left_alone(self):
        for line in ORDINARY:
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

    def test_short_commit_hashes_stay_full_ones_go(self):
        # The ledger keeps 12-character hashes for that reason: a full one reads as a random token.
        full = "3f2a9c1e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39"
        clean, _ = scrub.scrub_tree({"base": full[:12], "said": f"merged in {full[:7]}", "full": full})
        self.assertEqual(clean["base"], full[:12])
        self.assertEqual(clean["said"], f"merged in {full[:7]}")
        self.assertEqual(clean["full"], scrub.REDACTED)

    def test_scrub_tree(self):
        tree = {"a": ["ok", "key " + fake("github")], "b": {"c": 3}}
        clean, found = scrub.scrub_tree(tree)
        self.assertNotIn(fake("github"), str(clean))
        self.assertEqual(clean["b"], {"c": 3})
        self.assertTrue(found)


class SaidInSentences(unittest.TestCase):
    def test_lines_that_got_through(self):
        for text, secret in SAID:
            clean, found = scrub.scrub(text)
            self.assertNotIn(secret, clean, text)
            self.assertIn(scrub.REDACTED, clean, text)
            self.assertTrue(found, text)
            self.assertNotEqual(found, ["a random-looking token"], text)  # named, so the session start reports it
        # Some say nothing once the secret is gone, and remember() refuses them; the rest keep their words.
        self.assertEqual([scrub.mostly_secret(text) for text, _ in SAID],
                         [False, True, True, True, False, True, False, False, True, False, False])
        self.assertEqual(scrub.scrub(SAID[7][0])[0], f"PGPASSWORD={scrub.REDACTED} psql -h db.internal app")
        self.assertEqual(scrub.scrub(SAID[0][0])[0],
                         f"The staging DB password is {scrub.REDACTED}, use it for the seed script.")
        self.assertEqual(scrub.scrub(SAID[4][0])[0], f"admin login: root / {scrub.REDACTED}")

    def test_base64_secrets_with_slashes(self):
        for text, secret in [
            ("wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
            ("export AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "bPxRfiCY"),
            ("the AWS secret key: je7MtGbClwBF/2Zp9Utk/h3yCo8nvbEXAMPLEKEY", "je7MtGbClwBF"),
            ("random base64 Zq8+Lm2/Xp4Rt7Wv1Yb9Nc3Kd6Hf0Jg5=", "Xp4Rt7Wv1Yb9"),
        ]:
            clean, _ = scrub.scrub(text)
            self.assertNotIn(secret, clean, text)

    def test_other_ways_people_say_a_secret(self):
        for text, secret in [
            ("the password is swordfish", "swordfish"),
            ("The password is: hunter2", "hunter2"),
            ("The office wifi password is butterfly", "butterfly"),
            ("The admin password for prod is 'open sesame', don't share it", "open sesame"),
            ("The password used for staging is hunter2", "hunter2"),
            ("the github token we use is abcd1234efgh5678", "abcd1234efgh5678"),
            ("The password has been changed to Summer2024!", "Summer2024"),
            ("use hunter2 as the staging password", "hunter2"),
            ("log in as admin with password swordfish", "swordfish"),
            ("Login with admin:hunter2 on staging", "hunter2"),
            ("Credentials: admin / Admin123!", "Admin123"),
            ("The staging password is not hunter2 anymore, it's hunter3", "hunter3"),
            ("the deploy key (staging) is 5f9a7c3e1b", "5f9a7c3e1b"),
            ("The license key is 4X7K-9QP2-M3ZT-8WRL", "9QP2"),
            ("The PIN is 4821", "4821"),
            ("Our 2FA backup codes are 1234-5678", "1234-5678"),
            ("The wifi password is correct horse battery staple, ask Maria if it fails", "horse battery staple"),
            ("correct horse battery staple is the wifi password", "horse battery staple"),
            ("The seed phrase is apple banana cherry delta echo fox", "banana cherry"),
            ("Use 8f2k9x7q4m1n6b3v for staging calls", "8f2k9x7q4m1n6b3v"),
            ("curl -H 'Authorization: Basic YWRtaW46aHVudGVyMg==' https://api.example.com", "YWRtaW46aHVudGVyMg"),
            ("Post alerts to https://hooks.example.com/services/T0AB12CD/B0XY34ZW/k9Qm2Lp7Xr4Tn8Vw1Zs6Yb3H",
             "k9Qm2Lp7Xr4Tn8Vw1Zs6Yb3H"),
        ]:
            clean, found = scrub.scrub(text)
            self.assertNotIn(secret, clean, text)
            self.assertTrue(found, text)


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
