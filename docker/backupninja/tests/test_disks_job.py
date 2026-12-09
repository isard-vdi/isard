"""The disks job hands the borg handler the options the repository takes, nothing from the cfg."""

import pathlib
import string

ROOT = pathlib.Path(__file__).resolve().parents[1]
JOB = ROOT / "backup.d" / "82-disks-borg.borg"
RUN = ROOT / "run.sh"
COMPOSE = ROOT.parents[1] / "docker-compose-parts" / "backupninja.yml"
SPARSE = "--sparse --chunker-params fixed,4194304"


def _render(env):
    # envsubst semantics: unset variables become empty strings
    class _Env(dict):
        def __missing__(self, key):
            return ""

    return string.Template(JOB.read_text()).substitute(_Env(env))


def _source_section(text):
    section, out = None, {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == "[source]" and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def test_the_repository_choice_reaches_the_handler():
    source = _source_section(_render({"DISKS_REPO_CREATE_OPTIONS": SPARSE}))
    assert source["create_options"] == SPARSE


def test_the_old_cfg_variable_changes_nothing():
    env = {"DISKS_REPO_CREATE_OPTIONS": "", "BACKUP_DISKS_CREATE_OPTIONS": SPARSE}
    assert _source_section(_render(env))["create_options"] == ""


def test_run_sh_sets_the_options_whatever_the_environment_holds():
    text = RUN.read_text()
    # reset before the tool is asked, so nothing from outside survives
    reset = text.index('DISKS_REPO_CREATE_OPTIONS=""')
    assert reset < text.index("isardvdi-backup-create-options /backup/disks")
    assert "export DISKS_REPO_CREATE_OPTIONS" in text


def test_compose_passes_no_create_options():
    assert "CREATE_OPTIONS" not in COMPOSE.read_text()
