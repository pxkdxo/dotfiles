import unittest

from common import expand, prepare


class ExpandTests(unittest.TestCase):
    def test_substitutes_once_without_reinterpreting_values(self):
        self.assertEqual(
            expand({"env": {"X": "${TOKEN}"}}, {"TOKEN": "a$()${OTHER}"}),
            {"env": {"X": "a$()${OTHER}"}},
        )

    def test_standard_template_syntax(self):
        self.assertEqual(
            expand("$HOST/${PATH}/$$", {"HOST": "example", "PATH": "api"}), "example/api/$"
        )

    def test_missing_variable_is_named(self):
        with self.assertRaisesRegex(ValueError, "TOKEN"):
            expand("${TOKEN}", {})

    def test_shell_defaults_are_rejected(self):
        with self.assertRaises(ValueError):
            expand("${NAME:-default}", {})


class PrepareTests(unittest.TestCase):
    def test_empty_credential_fails(self):
        with self.assertRaisesRegex(ValueError, "TOKEN"):
            prepare({"command": "example", "env": {"KEY": "${TOKEN}"}}, {"TOKEN": ""})

    def test_literal_empty_setting_is_allowed(self):
        self.assertEqual(
            prepare({"command": "example", "env": {"OPTION": ""}}, {}).env["OPTION"], ""
        )

    def test_child_env_holds_only_inherited_and_declared_variables(self):
        backend = prepare(
            {
                "command": "example",
                "args": ["--region", "${AWS_REGION}"],
                "env": {"KEY": "${TOKEN}"},
            },
            {"AWS_REGION": "us-west-2", "TOKEN": "secret", "PATH": "/bin", "UNRELATED": "x"},
        )
        self.assertEqual(backend.args, ["--region", "us-west-2"])
        self.assertEqual(backend.env, {"PATH": "/bin", "KEY": "secret"})


if __name__ == "__main__":
    unittest.main()
