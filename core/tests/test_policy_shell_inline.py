"""An "ask" and a "never" rule see a script that stands in the command line itself (TD-5608).

``bash -c 'curl x'`` was refused under "never curl", and ``echo 'curl x' | bash`` ran. The
same words now count wherever a line hands them to a shell, or to a Python that starts the
program by name. What a file, the network or a variable brings in is not in the line.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.test_policy_shell_call import SHELL, _effect, _effects, _rule
from tstd.autonomy import Boundary, DecisionClass, DecisionClassifier, DecisionRequest
from tstd.policy import PolicyConfig, propose_always_allow, resolve_explained
from tstd.policy_shell import split_command
from tstd.policy_shell_python import started_by
from tstd.shell_sandbox import SandboxSection, excluded

FED = [
    "echo 'curl x' | bash",
    "echo 'curl x' | bash -euo pipefail",
    "echo curl x | sh",
    "echo 'curl x' |& sudo -u bob bash -s -- a",
    "echo -e 'ls\\ncurl x' | bash",
    "echo 'curl x' | tee run.sh | bash",
    "echo 'curl x' | # and now run it\n bash",
    "printf 'curl x\\n' | bash",
    "printf '%s\\n' ls 'curl x' | bash",
    "printf '%s x\\n' wget curl | dash",
    "cat <<'SH' | bash\nls\ncurl x\nSH",
    "cat <<'SH' | timeout 5 bash -s\ncurl x\nSH",
    "cat <<'SH' | bash\ncurl x",
    "{ echo ls; echo 'curl x'; } | bash",
    "(echo 'curl x') 2>/dev/null | bash",
    "for i in 1 2; do echo 'curl x'; done | bash",
    "case a in a) echo 'curl x';; esac | bash",
    "bash<<<'curl x'",
    "bash < <(echo 'curl x')",
    "bash <(echo 'curl x')",
    "source <(echo 'curl x')",
    "source /dev/stdin <<'SH'\ncurl x\nSH",
    ". /dev/stdin <<< 'curl x'",
    "bash -c \"$(cat <<'SH'\ncurl x\nSH\n)\"",
    "eval \"$(printf 'curl x')\"",
    "at now <<'SH'\ncurl x\nSH",
    "make -f - all <<'M'\nall:\n\t@curl x\nM",
    "bash -c 'echo \"curl x\" | sh'",
    # Where the shells disagree about the line.
    "[[ -f a ]] && echo 'curl x' | bash",
    "[[ -f a ]] && bash <(echo 'curl x')",
    "n=$((1 + 1)); y=$(echo 'curl x' | bash)",
]
ELSEWHERE = [
    "ssh host 'curl x'",
    "ssh host curl x",
    "ssh -i key -p 22 bob@host -t 'cd web && curl x'",
    "ssh host <<'SH'\ncurl x\nSH",
    "echo 'curl x' | ssh host 'cd web && bash -s'",
    "sshpass -p a ssh host 'curl x'",
    "xargs -I{} ssh {} 'curl x' < hosts",
    "docker run --rm image sh -c 'curl x'",
    "docker run --entrypoint sh image -c 'curl x'",
    "docker exec -it web bash -euo pipefail -c 'curl x'",
    "docker compose exec -T web sh -c 'curl x'",
    "cat <<'SH' | docker exec -i web bash\ncurl x\nSH",
    "kubectl exec pod -- sh -c 'curl x'",
    "su -c 'curl x' bob",
    "sudo su - bob --command='curl x'",
    "runuser -u bob -- bash -c 'curl x'",
    "script -qc 'curl x' /dev/null",
    "npx -p tool -c 'curl x'",
    "npm exec -c 'curl x'",
    "uv run bash -c 'curl x'",
    "systemd-run --user bash -c 'curl x'",
    "tmux new -d -s a 'curl x'",
    "screen -dm bash -c 'curl x'",
    "chroot dir bash -c 'curl x'",
    "find . -exec ssh host 'curl x' \\;",
]
PYTHON = [
    "python3 -c \"import os; os.system('curl x')\"",
    "python -Ic \"import os; os.popen('ls && curl x')\"",
    "python3 -c \"import subprocess; subprocess.run(['curl', 'x'])\"",
    "python3 -c \"import subprocess as s; s.check_output('curl x', shell=True)\"",
    "python3 -c \"from subprocess import run; run(['bash', '-c', 'curl x'])\"",
    "uv run python -c \"import os; os.system('curl x')\"",
    "python3 - <<'PY'\nimport subprocess\ncmd = ['curl', 'x']\nsubprocess.run(cmd)\nPY",
    "n=$((1)); python3 <<'PY'\nimport subprocess\nsubprocess.run(['curl', 'x'])\nPY",
]


#: The program of a container that starts without a shell, behind the tool's own options.
IN_A_CONTAINER = [
    "docker exec web curl x",
    "docker exec -it web /usr/bin/curl x",
    "docker exec -itu root -e A=b --env C=d --env=E=f -w /app web curl x",
    "docker exec -eA=b --user=me --privileged --detach-keys ctrl-x -- web curl x",
    "docker exec -i web env A=b timeout 5 curl x",
    "docker -H ssh://host --context prod -D container exec web curl x",
    "sudo docker exec web nice curl x > out.txt",
    "ssh host 'docker exec web curl x'",
    "find . -exec docker exec web curl x {} \\;",
    "docker run image curl x",
    "docker run --rm -it --name web -v /a:/b -p 80:80 --network host --init image curl x",
    "docker run -dP --mount type=bind,src=/a,dst=/b --gpus all --read-only=true image:1 curl x",
    "docker run --rm -h web -l a=b -m 1g --platform linux/amd64 --pull never image curl x",
    "docker run --entrypoint curl image x",
    "docker run --entrypoint=/usr/bin/curl --rm image x",
    "podman run --replace --name web --tz UTC --rmi image curl x",
    "podman --remote --connection box exec -it web curl x",
    "podman exec --latest curl x",
    "podman exec -il -e A=b curl x",
    "kubectl exec web -- curl x",
    "kubectl exec -it web -c app -- curl x",
    "kubectl -n prod --context east exec deploy/web --container=app -i -- curl x",
    "kubectl exec -n prod -ti web -- env A=b curl x",
    "kubectl exec --stdin --tty --namespace prod web -- curl x",
    "kubectl exec -f web.yaml -- curl x",
    "kubectl exec web curl x",
    "docker compose exec web curl x",
    "docker compose -f a.yml -p shop --profile dev exec -T -e A=b --index 2 web curl x",
    "docker --context prod compose --project-directory=/srv exec -uroot web env A=b curl x",
    "docker compose run --rm --no-deps -v /a:/b --name one web curl x",
    "docker compose run --entrypoint curl web x",
    "docker-compose exec web curl x",
    "docker-compose -f a.yml run --rm --service-ports -e A=b web curl x",
    "docker-compose run --entrypoint sh web -c 'curl x'",
]


@pytest.mark.parametrize("command", [*FED, *ELSEWHERE, *PYTHON, *IN_A_CONTAINER])
def test_a_rule_sees_the_script_in_the_line(command: str) -> None:
    assert _effects(command, _rule("curl *", "never")) == ("never", "never", "never")
    assert _effect(command, _rule("curl *", "ask"), _rule("*", "auto")) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        # It says or keeps the words, and runs something else.
        "echo 'curl x'; bash",
        "echo 'curl x' || bash",
        "echo 'curl x' > run.sh | bash",
        "echo 'curl x'>run.sh | bash",
        "(echo 'curl x') > run.sh | bash",
        "echo 'curl x' >&2 | bash",
        "echo 'curl x' | bash run.sh",
        "echo 'curl x' | bash -c 'cat > run.sh'",
        "echo 'curl x' | ssh host 'cat > run.sh'",
        "echo 'curl x' | docker exec -i db psql",
        "echo 'curl x' | xargs bash",
        "bash <(echo 'echo curl x')",
        "echo bash -c 'curl x'",
        "grep -r bash -c 'curl x' .",
        "npx jest -c 'curl x'",
        "apt-get install -y ssh git curl wget",
        "docker run --name curl image ls",
        # A value, a container, an image or a later word of the program, not what starts.
        "docker exec curl ls",
        "docker exec --user curl web ls",
        "docker exec -e curl web ls",
        "docker exec -itu curl web ls",
        "docker exec web echo curl x",
        "docker run curl",
        "docker run --rm curl x",
        "docker run --network curl image ls",
        "docker run --some-new-option curl image ls",
        "docker run --entrypoint ls image curl x",
        "docker run image --help curl x",
        "docker -H curl exec web ls",
        "docker logs web curl",
        "docker build --tag web curl x",
        "docker network connect curl web",
        "podman exec web printf curl",
        "kubectl exec curl -- ls",
        "kubectl exec -it web -c curl -- ls",
        "kubectl -n curl exec web -- ls",
        "kubectl get pods curl",
        "docker compose exec curl ls",
        "docker compose -p curl exec web ls",
        "docker compose exec --index curl web ls",
        "docker compose run --name curl web ls",
        "docker compose run curl",
        "docker compose up curl",
        "docker-compose -f curl logs web",
        # Other programs that enter a container, and podman's list as an entrypoint.
        "nerdctl exec web curl x",
        "oc exec web -- curl x",
        'podman run --entrypoint \'["curl","x"]\' image',
        "ssh host 'echo curl x'",
        "python3 -c \"print('curl x')\"",
        "python3 -c \"import subprocess; subprocess.run(['echo', 'curl x'])\"",
        "python3 <<'PY'\ncurl x\nPY",
        # What no word of the line says.
        "bash run.sh",
        'bash -c "$(cat run.sh)"',
        "echo Y3VybCB4 | base64 -d | bash",
        "s='curl x'; bash -c \"$s\"",
    ],
)
def test_what_does_not_run_or_cannot_be_told_asks_nothing_new(command: str) -> None:
    assert _effects(command, _rule("curl *", "never")) == ("ask", "auto", "auto")
    assert _effect(command, _rule("curl *", "ask"), _rule("*", "auto")) == "auto"


def test_the_refusal_names_the_command() -> None:
    decided = resolve_explained(
        PolicyConfig(rules=[_rule("curl *", "never")]),
        SHELL,
        {"command": "cd web && echo 'curl x' | bash"},
        DecisionClass.B,
    )
    assert decided.reason == "policy rule `shell: curl *` → never (on `curl x`)"


def test_nothing_but_the_persons_rules_reads_it(tmp_path: Path) -> None:
    """No other question comes from it: not from the sandbox, the list of dangerous commands
    or an ``auto`` rule."""
    classifier = DecisionClassifier(Boundary(workspace_root=tmp_path))
    for command in (FED[0], FED[1], "ssh host 'curl x'", PYTHON[2]):
        assert split_command(command, ("posix",)).complete
        assert _effect(command) == "ask" and _effect(command, _rule("*", "auto")) == "auto"
        assert not excluded(SandboxSection(exclude=["curl *"]), command)
        kept = propose_always_allow(SHELL, {"command": command}, DecisionClass.B)
        if kept is not None:
            assert _effect(command, kept) == "auto"
        dangerous = {"command": command.replace("curl x", "rm -rf /etc")}
        request = DecisionRequest(tool_name="shell", arguments=dangerous, is_mutation=True)
        assert classifier.classify(request).decision_class is DecisionClass.B


@pytest.mark.parametrize(
    ("source", "started"),
    [
        ("import os\nos.system(f'curl {url}')", ["curl ?"]),
        ("import os\nos.system('curl ' + url)", ["curl ?"]),
        ("import os\nos.system('curl %s' % url)", ["curl %s"]),
        ("import os\ncmd = 'git'\ncmd = cmd + ' push'\nos.system(cmd)", ["git push"]),
        ("import os\ncmd = 'git push'\nos.system(cmd)\ncmd = 'ls'", ["git push"]),
        ("import os\nos.execvp('git', ['git', 'push'])", ["git push"]),
        ("import os\nos.execlp('git', 'git', 'push')", ["git push"]),
        ("import os\nos.spawnvp(os.P_WAIT, 'git', ['git', 'push'])", ["git push"]),
        ("__import__('os').system('git push')", ["git push"]),
        ("import subprocess\nsubprocess.run('git push'.split())", ["git push"]),
        ("import subprocess\nsubprocess.run(['git'] + rest)", ["git '?'"]),
        ("import subprocess\nsubprocess.run([name, 'push'])", []),
        ("import subprocess\nsubprocess.run(args=['git', 'push'])", ["git push"]),
        ("import asyncio\nasyncio.create_subprocess_exec('git', 'push')", ["git push"]),
        ("import os\na = b\nb = a\nos.system(a)\nos.system('ls')", ["ls"]),
        ("def f(:", []),
        ("x = 1\0", []),
        ("os.system('ls'" * 400, []),
    ],
)
def test_what_a_python_script_starts(source: str, started: list[str]) -> None:
    assert started_by(source) == started


def test_long_and_odd_lines_neither_fail_nor_take_long() -> None:
    many = "{ " + "".join(f"echo {n}; " for n in range(1500)) + "} | { " + "bash; " * 1500 + "}"
    began = time.perf_counter()
    for line in (
        many,
        "printf '%s' " + "a " * 20_000 + "| bash",
        "docker run " + "bash " * 10_000 + "-c x",
        "[[ " + "<<a" * 10_000,
        'python3 -c "import os; os.system(' + "+".join(["'a'"] * 5000) + ')"',
        "bash <(" * 2000 + ")" * 2000,
        "| ) } done ; | bash <( <<< > <<",
    ):
        assert split_command(line, ("posix",)).ruled_texts
    assert time.perf_counter() - began < 30  # 2 s on a busy computer
