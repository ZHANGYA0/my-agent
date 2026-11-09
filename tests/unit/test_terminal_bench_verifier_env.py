import pytest

from scripts.terminal_bench_verifier_env import requirements, rewrite_sources


def test_only_uri_changes_preserves_suite_and_keyring():
    original = (
        "Types: deb\nURIs: http://deb.debian.org/debian\n"
        "Suites: bookworm bookworm-updates\nComponents: main\n"
        "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n"
    )
    actual = rewrite_sources(original, "https://mirrors.ustc.edu.cn")
    assert actual == original.replace("http://deb.debian.org", "https://mirrors.ustc.edu.cn")


def test_security_repo_path_preserved():
    text = "deb http://security.debian.org/debian-security trixie-security main\n"
    assert rewrite_sources(text, "https://mirrors.ustc.edu.cn") == (
        "deb https://mirrors.ustc.edu.cn/debian-security trixie-security main\n"
    )


def test_unknown_origins_untouched():
    text = "deb https://private.example/repo stable main\n"
    assert rewrite_sources(text, "https://mirrors.ustc.edu.cn") == text


@pytest.mark.parametrize(
    "mirror",
    [
        "http://mirrors.ustc.edu.cn",
        "https://unapproved.example",
        "https://user:pass@mirrors.ustc.edu.cn",
    ],
)
def test_unapproved_or_insecure_mirror_rejected(mirror):
    with pytest.raises(ValueError):
        rewrite_sources("deb http://deb.debian.org/debian bookworm main", mirror)


def test_no_disabling_authentication():
    with pytest.raises(ValueError):
        rewrite_sources(
            "deb [trusted=yes] http://deb.debian.org/debian bookworm main",
            "https://mirrors.ustc.edu.cn",
        )


def test_literal_original_requirements_only():
    packages, uv = requirements(
        "apt-get install -y curl git libgl1\n"
        "curl -LsSf https://astral.sh/uv/0.9.5/install.sh | sh\n"
        "uvx -w pytest==8.4.1 pytest /tests/test_outputs.py\n"
    )
    assert packages == ["curl", "git", "libgl1"]
    assert uv == "0.9.5"


def test_shell_injection_is_not_a_package_requirement():
    assert requirements("apt-get install -y curl; echo unexpected\n") == ([], None)


def test_conflicting_uv_versions_rejected():
    with pytest.raises(ValueError):
        requirements("https://astral.sh/uv/0.9.5/install.sh\nhttps://astral.sh/uv/0.9.6/install.sh")
