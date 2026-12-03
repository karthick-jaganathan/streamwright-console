#!/usr/bin/env python
# /*************************************************************************
# * Copyright 2026 Karthick Jaganathan
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# * https://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# **************************************************************************/
"""console.yaml as `streamwright validate` and the MCP tools see it, through core's service configs (the
`streamwright.service_configs` entry point): its schema, guide and checks, of a file or of a text."""

import re

import pytest
import yaml
from streamwright.core.service_configs import service_config_of, service_kinds
from streamwright.core.validation.engine import is_valid, validate_file, validate_paths

from streamwright.console.config.service import CONSOLE


def _clients():
    return {"acme": {"stores": {"main": {"state": {"url": "sqlite:///state.db"}}}}}


def test_core_finds_the_console_through_its_entry_point():
    assert "console" in service_kinds() and service_config_of({"kind": "console"}) is CONSOLE


def test_the_guide_example_fits_its_schema_and_its_checks():
    jsonschema = pytest.importorskip("jsonschema")
    example = re.search(r"```yaml\n(.*?)```", CONSOLE.guide(), re.S).group(1)
    jsonschema.Draft7Validator(CONSOLE.json_schema()).validate(yaml.safe_load(example))
    issues = CONSOLE.validate(text=example)
    assert issues and {issue.code for issue in issues} == {"files-not-read"}
    assert is_valid(issues, strict=True)


@pytest.mark.parametrize("data", [
    {"clients": _clients(), "cors": {"origins": ["https://ui.example.com"]}},
    {"bind": "0.0.0.0:8090", "clients": _clients()},
    {"clients": {"acme": {"stores": {"main": {"state": {"sqlite": "state.db"}}}}}},
], ids=["unknown-key", "needs-auth", "job-state-shorthand"])
def test_a_text_has_the_problems_of_its_file(tmp_path, data):
    path = tmp_path / "console.yaml"
    path.write_text(yaml.safe_dump({"kind": "console", **data}))
    by_path = [issue.message for issue in validate_file(str(path))]
    assert by_path and [issue.message for issue in CONSOLE.validate(text=path.read_text())] == by_path


def test_a_text_says_what_it_names_but_cannot_read():
    only_included = CONSOLE.validate(text=yaml.safe_dump({"kind": "console", "include": ["clients/*.yaml"]}))
    assert [issue.code for issue in only_included] == ["files-not-read"]     # its clients are in those files


def test_every_definition_and_top_level_key_says_what_it_is():
    built = CONSOLE.json_schema()
    assert [name for name, part in [*built["definitions"].items(), *built["properties"].items()]
            if not part.get("description")] == []


def test_a_console_schema_says_what_a_console_takes_not_what_serve_or_a_job_does():
    client = CONSOLE.json_schema()["properties"]["clients"]["additionalProperties"]["properties"]
    assert "declaring the client" in client["stores"]["additionalProperties"]["properties"]["state"][
        "properties"]["url"]["description"]
    assert client["lookups"]["additionalProperties"]["properties"]["type"]["enum"] == [
        "command", "function", "aws_secretsmanager"]
    problems = CONSOLE.validate(text=yaml.safe_dump({"kind": "console", "clients": {"acme": {
        "stores": {"main": {"state": {"url": "sqlite:///s.db"}}},
        "lookups": {"reg": {"type": "database", "connection": "c", "query": "SELECT 1"}}}}}))
    assert [issue.message for issue in problems] == [           # one problem: its keys are not reported as unknown
        "clients.acme.lookups.reg.type: 'database' is not one of command, function, aws_secretsmanager; a database "
        "lookup needs a job's connections, and a console has none"]
    assert [issue.message for issue in CONSOLE.validate(text="kind: serve\njobs: {}\n")] == [     # one problem
        "kind: 'serve' is not one of console; a serve.yaml: `streamwright serve` serves it"]


def test_a_folder_checks_the_files_a_console_yaml_includes_through_it(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients" / "acme.yaml").write_text(yaml.safe_dump({"clients": _clients()}))    # no kind needed
    (tmp_path / "console.yaml").write_text("kind: console\ninclude: [clients/*.yaml]\n")
    assert validate_paths([str(tmp_path)]) == ([str(tmp_path / "console.yaml")], [])


def test_a_folder_is_its_file(tmp_path):
    (tmp_path / "console.yml").write_text("kind: console\nclients:\n  a: {stores: {m: {state: {url: "
                                          "'sqlite:///s.db'}}}}\n")
    assert CONSOLE.validate(str(tmp_path)) == []
