"""Which commands the app may name as "run it again" (TD-5609)."""

from __future__ import annotations

import pytest

from tstd.run_again import may_run_again, only_asks, service_asks
from tstd.shell_parts import parts

#: They check, build or look, and nothing else, whoever wrote the project.
PLAIN = """
npm test
npm t
npm run -s build
npm --prefix ui test
make -C api test
make test-all
pnpm --filter web build
cd api && npm test
python -m pytest -q && ruff check .
python3 -m pytest tests/test_send.py -k mail -x -q
python manage.py test
npx tsc --noEmit
npx eslint . --max-warnings 0
npx prettier --check src
ruff format --check src
cargo test
cargo fmt --check
go vet ./... && go test -run=Send ./cmd/send
node --test tests/
cmake --build build
cypress run
./gradlew build
./mvnw -q verify
docker compose exec -T app npm test
bash -c "npm test | tail -20"
npm test 2>&1 | tail -5
CI=1 timeout 60 npm test
grep -c @ report.md
cat sent.log
git diff --stat
"""

#: Each has a word that says check, and each does something besides, or may.
SENDS = """
./check_and_send.sh
./verify_and_pay.sh
./test_payment.sh
./build_and_deploy.sh
./test_and_deploy.sh
./send_test.sh
sh tests/send.sh
python3 build_and_send.py
./send.sh --check
./mail --test
npm run build:deploy
npm run test:send
npm run check:mail
npm run build -- --publish always
npm test -- --publish
npm test && ./send.sh
npm run build && npm publish
npm test && $(./send.sh)
pytest <<< "$(./send.sh)"
pytest -q && git push
pytest --send-real-mail
SEND=1 npm test
make
make all
make ci
make test-email
make test ./pay.sh
./gradlew build publish
mvn verify deploy
rake test release
tox -e publish
cargo publish
cmake --build . --target deploy
cmake --install build
dotnet build -t:Publish
docker compose up --build -d
ruff check --fix .
npm run lint -- --fix
xcodebuild archive
terraform test
node -e "require('./send')" test
test -n "$(./send.sh)"
./test
"""

#: Scripts of the project's own that say nothing but that they check.
SCRIPTS = """
./run_tests.sh
./check
scripts/test.sh
sh test.sh
bash build.sh -q
python check.py
"""

SENTENCES = """
./send.sh
./mail --sent
npm run deploy
./send.sh completes and prints sent to for all
Verify that ./send.sh sends all
the tests pass
Run the tests
"""


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line]


@pytest.mark.parametrize("command", _lines(PLAIN))
def test_what_only_checks_or_looks_may_run_again(command: str) -> None:
    assert may_run_again(command)


@pytest.mark.parametrize("command", [*_lines(SENDS), *_lines(SENTENCES), ""])
def test_a_word_that_says_check_is_not_enough(command: str) -> None:
    assert not may_run_again(command)
    assert not may_run_again(command, scripts=True)


@pytest.mark.parametrize("command", _lines(SCRIPTS))
def test_a_script_is_believed_only_where_the_step_edited(command: str) -> None:
    assert may_run_again(command, scripts=True)
    assert not may_run_again(command)


def test_a_script_in_the_text_that_a_command_is_fed_runs_too() -> None:
    """The shell runs it first, unless the word that ends the text is quoted."""
    assert not may_run_again("pytest <<EOF\n$(./send.sh)\nEOF", scripts=True)
    assert not may_run_again("cat <<EOF\n`./send.sh`\nEOF")
    assert may_run_again("cat <<'EOF'\n$(./send.sh)\nEOF")


def test_a_command_that_was_cut_short_is_not_known() -> None:
    assert may_run_again("npm test && npm run build")
    assert not may_run_again("npm test && npm run build\u2026")
    assert not may_run_again("pytest -q tests/a.py \u2026")


ASKS = """
./mail --sent
./mail list
python3 tools/pay.py --paid
kubectl get pods
gh run list
aws s3 ls s3://site
aws s3api list-objects --bucket site
curl -fsSL https://example.com/
"""

#: The word is there, and it is a name, a value or a part of another word.
DOES = """
./send.sh
./send.sh --list guests.csv
./send.sh list ann
./mail --sent-again
./mark paid
python3 list.py
python3 -c "print(1)" list
docker stop status-page
heroku ps:scale web=1
gh pr create --title list
npm run list
curl -X POST https://example.com/send
curl -sd to=ann https://example.com/send
curl https://example.com/send?to=ann
"""


@pytest.mark.parametrize("command", _lines(ASKS))
def test_these_say_that_they_only_ask(command: str) -> None:
    assert [only_asks(part) for part in parts(command) or ()] == [True]


@pytest.mark.parametrize("command", _lines(DOES))
def test_these_may_do_something(command: str) -> None:
    assert [only_asks(part) for part in parts(command) or ()] == [False]


def test_a_tool_of_a_service_goes_by_its_first_word() -> None:
    assert all(map(service_asks, ("list_sent", "getMessage", "search")))
    assert not any(map(service_asks, ("send", "mark_read", "get_or_create", "listen", "")))
