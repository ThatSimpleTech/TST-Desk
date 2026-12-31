# Whole jobs

A whole job starts an engine as the app does, plays the person and the model, and checks
what the person gets. An engine is a command; the jobs know it only by its socket, its files
and its exit. So the same jobs say whether an engine in another language does what this one
does, and `compare` lists every difference between two of them.

**An engine is as good as today's when no job is red and `compare` against today's engine shows no
difference.** The one without the other is not enough: a job looks at what it is about, and much
that a person would notice, such as a chat's file that others can read or a time without its zone,
stands in no job of its own. So make two recordings, one of each engine, and compare them:

    cd core
    uv run python -m wholejobs                       # all jobs, some side by side
    uv run python -m wholejobs stopping              # one file of jobs, or one job by its name
    uv run python -m wholejobs --list                # what there is, and what each job protects
    uv run python -m wholejobs --keep /tmp/one       # keep the recordings
    uv run python -m wholejobs --engine "/path/to/tstd" --keep /tmp/other
    uv run python -m wholejobs compare /tmp/one /tmp/other
    uv run pytest wholejobs                          # the same jobs, and the runner's own tests

`--parts 2` says how many run side by side. `--show DIR` lets the engine read a folder it
needs beside its own. Whole jobs need Linux with `unshare` (util-linux) and `ip` (iproute2),
no root. Where a box cannot be made pytest skips them, and is red with `WHOLE_JOBS_REQUIRED=1`,
as on GitHub. `WHOLE_JOBS_ENGINE`, `_PARTS` and `_KEEP` are for pytest what the options are here.

## A job

One file in `jobs/` for each subject; every file there is found by itself. A job is a
function, its name is the job's name, and one sentence says what it protects:

```python
"""The person stops what is going on."""

from wholejobs import Job, equal, job, say, wait


@job("Stop in the middle of an answer ends the turn, keeps what came, and the chat goes on.")
async def stop_in_an_answer(j: Job) -> None:
    j.model.will(
        say("One. ", "Two. ", wait("in the middle"), "Three."),
        say("I am here.", asked="Are you there?"),
    )
    window = await j.open_chat()
    await window.write("Count to three.")
    await window.sees("Two. ")
    await window.stop()
    end = await window.end()
    equal(end["error_code"], "stopped", "how the turn ended")
    equal(window.answer(), "One. Two. ", "the answer after Stop")
    await window.say("Are you there?")
    equal(window.answer(), "I am here.", "the next answer")
```

Check what a person or a window can see: how the turn ended, the answer, the files, how often
the model was asked. Not how the engine is built, and not what its log says.

A job that takes more than some 20 s says `long=True`. It is begun before the others, so that
nobody waits for it at the end.

**The settings are the shipped ones.** `open_chat()` does what a person does on a new
computer: the server's address, a key, one try of the model, a project folder. A job that needs
another setting makes it the way the window does, and says so in a comment:

```python
# The short review: this job is about the list alone.
await window.ask("set_config_value", "config_editor", path=["loop", "review"], value="basic")
```

### The model

`j.model.will(...)` gives the answers, in the order in which they are asked for. When the engine
asks once more than that, or an answer is left over, the job is red.

| write | the model |
| --- | --- |
| `say("One. ", "Two.")` | answers in words; each text is one piece of the stream |
| `say(think("Hm. "), "Yes.")` | thinks aloud first |
| `call("fs_read", path="notes.txt")` | calls a tool |
| `call_text("fs_read", '{"path": ', '"notes.txt"}')` | the same, with the arguments in pieces, right or wrong |
| `together(say("I look."), call(...), call(...))` | words and calls, or several calls, in one answer |
| `todo(("Step", "in_progress"), goal="...")` | writes its list, with a goal the first time |
| `*ending("Step", "sh check.sh", "Done.")` | the two calls that bring a list of one step to a good end |
| `*reviewed("Step", "sh check.sh", "Done.")` | the four that do it where a review comes |
| `say("One. ", wait("half"), "Two.")` | stops in the middle until the job says `j.model.go_on("half")` |
| `say("One. ", pause(2), "Two.")` | is slow, by the clock; `wait` needs none |
| `say("One. ", cut())` | the connection drops |
| `refuse(402, "no money left")` | the server refuses |
| `raw(b"data: ...")` | sends exactly these bytes |
| `say(..., finish="length", usage=(9000, 12, 0))` | another reason for the end; tokens in, out, from the cache |

`asked=` checks the request that gets the answer: a text that must be in what is new since the
model's last answer, or a function that gets the `Request` (`new`, `text`, `system`, `tools`,
`messages`, `body`, `model`). Put one on most answers: a job whose conversation has drifted is
then red at that place and not somewhere later.

- `j.model.when(lambda r: "helper" in r.system, say("..."))` answers requests that come beside
  the others (a helper, a side question). The try of a new model and the question what to
  remember of a chat come in every job; they have answers already. Asked while the app is quit,
  the second gets no answer: the engine hangs up long before a real model would have one.
- `j.model.calls` has the requests, without those two; `j.model.requests` has all.
- `await j.model.stop()` takes the server away, `await j.model.start()` brings it back.
- `j.model.models[0]["vision"] = True` before `open_chat()` gives the model eyes, for a job
  with pictures. A second row in `models` is a second model of the same server.
- `await j.another_model()` is a second server: `await window.add_model(KEY, that, "Backup")`.

With the shipped settings a command that changes something needs a goal first, asks for leave,
and is followed by questions of the app's ("Before you end, compare", or, with several steps,
"You marked ... done" and "Review round 1"). A turn with
three calls is asked how the goal stands, too: answer `say("Goal: met")`. See `jobs/work.py` for
the whole way, and write `approving=True` where the leave is not the point.

### The person

| write | the person |
| --- | --- |
| `window = await j.open_chat()` | opens the app for the first time, up to an open chat |
| `await window.say("text", {"a.png": data})` | writes, with files if you like, and reads until the turn is over |
| `await window.write("text")`, then `await window.end()` | the same in two steps |
| `await window.sees("Two. ")` | waits until this stands in the answer |
| `await window.approve()`, `.deny()` | answers the next card that asks for leave |
| `await window.say("text", approving=True)` | says yes to every card until the turn is over |
| `await window.choose("red")` | answers the model's question |
| `await window.stop()` | presses Stop |
| `await window.new_chat()` | starts one more chat in the same folder and shows it |
| `await window.leave()`, `await window.come_back()` | closes the window; comes back for what it missed |
| `await window.vanish()` | the window is gone without a word |
| `window.hold()`, `window.read_on()` | reads nothing more; reads again |
| `await j.window()` and `await second.show(window.chat)` | a second window on the same chat |
| `await j.phone(window)` | a phone, paired with the code the window shows |
| `await window.ask("rename_session", "session_list", ...)` | any other message, and the kind that answers it |
| `await window.wait("todo_loop", kind="goal_set")` | the next message of a kind with these fields |
| `read(svg)` of `wholejobs.picture` | scans the square code the window shows; what stands in it |
| `await j.line(Way(headers={"Origin": "http://..."}))` | a connection that has said nothing yet; `.over` says how it ended |

`window.answer()` is the answer on the screen, `window.messages` everything the window got, with
the events of a `replay_events` one by one. Take the answer and not one message: an engine may join
the model's pieces or cut them otherwise. `window.numbers()` has every number of the chat, also those
that a joined piece stands for. A
wait ends as soon as the message is there, and fails after a minute, or at once when the engine
tells an error (`wait("error")` for a job that expects one).

Many kinds of message also come when nobody asked: the settings when a phone has connected, the
list of chats when a turn is over. `ask` does not take such a one for its answer. Right after the
question it asks something aside that changes nothing (`parse_job`); the engine answers a window in
turn, so the answer is the last of its kind before the one to that. What is about another chat is
told from the answer by a function:
`await window.ask("cancel", "session_state", lambda m: m["state"] == "cancelled", session_id=chat)`.
With `send` and `wait` a job has to say itself which message it means, with fields or `fits=`.

### Files and the engine

- `j.put("notes.txt", "hello\n")` before the start, `j.read("notes.txt")` and `j.files()` after.
  `j.work` is the project, `j.data` the engine's data folder, `j.home` the home, and
  `j.files_with("a text")` names the engine's files in which a text can be read. A job about old
  or broken data writes it to `j.data` before the first window.
- For something secret, `leaks.shown(j, key)` names the messages to any window or phone in which it can
  be read, and `leaks.kept(key)` the files, in the home, the project and `/tmp`, too. Both read a
  stream as a person does: in one piece, however it was cut.
- `j.repository()` makes the project a git repository with one commit; `j.git("log")` is what git says.
- `j.program("podman", "#!/bin/sh\n...")` gives the person's computer a program: a stand-in for one
  that cannot be in the box. See `jobs/alone.py`. `browser.py` is one for Google Chrome, with which
  the agent looks at pages: see `jobs/pages.py`.
- `j.keys()` is what stands in the key store.
- `await j.engine.end()` quits the engine as the app does, `await j.engine.kill()` stops it and
  all it started at once, `await j.start()` starts it again. Then `await window.come_back()`.
  Before a kill, `await j.saved("Two. ")` waits until a chat's file has the text, in however many
  pieces, and the engine has written nothing for a second. Without it the clock decides what is there after the restart,
  and two runs differ. `await j.start_again(window)` starts the engine and
  connects the window, which shows no chat yet, but the engine has woken it: a chat is woken by the
  first message that names it, and what is written then comes as the past or as news by chance.
  Two of these messages change places, too, so such a job says `may_swap=WOKEN`.
- A job that ends the engine in another way, by a signal or a message of the window, says
  `j.engine.will_end()` before and gets the exit code from `await j.engine.ended()`.
- `j.engine.log_level = "ERROR"` before a start is the word the app gives the engine for its log.
- `j.tell("the engine was there for 0.7 s after its app")` stands beside the job's result, in
  `job.json`, too: for a time that is told. Whether it is too long the job has to say itself.
- `await j.engine.ended()` waits until it has ended by itself and gives its exit code. A job that
  is about that starts it with `await j.engine.start(parent=...)` or with `j.engine.words()`.

### What every job checks by itself

- The model was asked for all its answers and for no more.
- No window missed a message of its chat.
- The key the person typed stands in the key store and nowhere else: in no message, no request's
  text, no file of the engine's, none in the home, the project, `/tmp` or `/dev/shm`, and not in what
  was given to the browser (`leaks.py`).
- No file the engine makes in its data folder can be read by others who use the computer. Those that
  may are named in `always.py` with their reason. What the job put there before a start is left out,
  and the rights of folders are not looked at.
- The app would not have given up on a start (`start_sign.py` has its numbers): there is a port
  file within 30 s, or signs in `starting.json` that are fresh and count on, for 300 s at most; and
  the count does not stand still for 30 s, after the port is open neither.
- The engine ends with 0, within 10 s of being asked to. That is the most the app takes for all of
  its own end. For the engine alone it has only 5 s: after that it kills it, and what was not on
  the disk by then is lost. How long each took is in `job.json`, as `ended_after`.
- When it has ended, nothing it started is still at work a second later.

A check that is to hold for every job is called from `look` in `always.py`, whatever file it is
in. It gets the finished job, with the box still there, and gives a sentence for each thing that
is wrong.

## When a job is red

The line says what was expected and what came, and where the recording is. A red job keeps its
recording without `--keep`, too.

    job.json                 how it ended, times, calls, bytes the engine wrote
    why.txt                  where in the job it stopped
    windows/1.jsonl          every message of window 1, both ways, as it was sent
    model/calls.jsonl        each call: when, headers, which answer it got, how that went
    model/001-request.json   what the engine sent, letter for letter
    before/ after/           the project and the data folder, before the first start and at the end
    engine/stderr-1.txt      the engine's own output; its log is after/data/logs/
    keys.json opened.txt     the key store; what would have been opened in a browser
    box.txt                  what the job printed: use `print` while you write one

Look first at the last lines of `windows/1.jsonl` and at the end of the last request.

`the engine ended with 1, 6.3 s after it was asked` can come from the computer: today's engine gives
itself 5 s to quit, and a disk that is busy with something else can take longer. Its log, in
`after/data/logs/`, then says `shutdown exceeded the 5s budget`, and other jobs of the same moment quit
slowly, too.

A job that finds a fault of today's engine: tell the fault, with the recording. Don't bend the check
until it is green. Write the job as it should be and mark it with what it says when it meets the
fault, and the fault with its proof:

```python
@job("...", known_fault={"'Two. ' is not in": "A window that ... loses ...: 20 of 20 runs."})
```

It is then told as `known`, beside the good ones, and the run is not red for it. The job goes on
after the check that met the fault, to its other checks and to those of every job, and when one of
them fails, too, it is `BAD`, with the words of that one. Red with any other words it is `BAD` like
every job. `equal`, `true` and the others give back whether they held; use that for a check that
can only say the same fault once more: `if equal(...):`. When the fault is mended `pytest
wholejobs` asks for the mark to be taken away; with another engine it does not. Make the fault show
in every run, or the mark says nothing. Where only the clock decides whether it shows, add
`by_chance=True`: a run without it is good, too. A job that finds several at once is marked with
its whole sentence: then it is red, too, when one of them is mended or another is added.

## Two engines side by side

`compare` reads two `--keep` folders and lists what differs: requests letter for letter, messages
by their content, files, names and rights of the files, how the engine ended. What two good runs
need not share is put into a fixed form first. That list is `steady.py`, the only one, each entry
with its reason. Ids that are made up may differ, but they have to be used alike: a message under
the wrong chat's id is told. A time may differ within the run, written in the same way. The picture for
a phone's camera counts by what stands in it, not by how it is drawn.

How files are compared:

| file | how | why |
| --- | --- | --- |
| `.json` in the data folder | by its content | the order of the fields, blanks and line breaks are the engine's own affair |
| `.jsonl` in the data folder | line by line, each by its content | so are they here, but not which message comes after which |
| databases | table by table, by their rows | the bytes also hold free room and what was deleted |
| `.yaml` in the data folder | letter for letter | settings a person opens and changes by hand: the order and the remarks are theirs |
| `sessions/*/artifacts/*` | letter for letter | files the work has given out; the person gets this copy back |
| all others there | letter for letter | the key of the phones, the list of messages already taken: another program or the next start reads them as they are |
| the project | letter for letter | they are the person's own, and other programs read them |
| requests to the model | letter for letter | a server finds what it has kept of a chat by the letters it begins with |

**The form is today's, to the letter.** Another engine writes a time as today's does, with `+00:00`
and not with `Z`, an id with its dashes, a whole number as `0.0` where today's writes `0.0`, and
each piece of the model's answer as one message. `compare` tells every other form as a difference,
though it may mean the same: older phone apps read these messages, and an older app has to read the
files. The order of the fields and the blanks in a message or a `.json` file are free. So is whether a
chat's past comes piece by piece or in one, as `replay_events`, to a window that asked for that.

Some things come by the clock and not when somebody asks: pings, the list of chats when something in
it has changed, the settings (`setup_state`) when a phone comes or another window has changed them,
the engine's own look at the models half a minute after a start. How many come is a matter of
chance, so `compare` does not count them against each other. It tells when no chance explains it
(`unasked.py`): when the times between them cannot be the same in both, or when one has more than
twice as many lists or settings (and three).

What such a list or such settings say is compared at the end. The runner asks for both once more
when all is over: that answer has to be the same, and so has what it says that the last one before
it did not, which is what the window still did not know. Settings that a window asked for with `ask`
are compared at their place, too, each of them.

`SLOWER` names the jobs that took more than twice as long in one run and at least two seconds
longer. That is told, not judged, and `compare` still ends with 0: a busy computer does it, too. So
with an engine that stays longer after its app is gone: `engine-comes-and-goes` tells how long it was,
and is red over 10 s.
`by chance` is a job whose known fault only the clock brings out (see `by_chance` above) and that
met it in one run only; what differs is told, and is no difference when it is that fault alone.
With words after the job's name it says that in one run only the last list a window was sent
unasked calls a chat at work that is not. Today's engine sends a list a moment after the work is
over, so a window that goes before that moment is left with the old one. One such line in many jobs
is chance; when many jobs have it, one of the engines does not tell every window that the work is
over.

The same engine twice gives no difference. Where the place of a message among the others really
changes from run to run, because two things go on at once, the job says which kind and why. It is
then compared apart from the others:

```python
@job("...", may_swap={"cost_update": "The helper's cost is told beside the answer."})
```

`requests` stands for the calls to the model; they are then compared by the answer they got. With
`worktree_state.note` the messages of a kind may change places among themselves, too: each note is
compared apart.

First look whether the job itself leaves something to the clock. A window that comes back while
an answer flows gets a part of it as a replay and the rest as it is said, each time another part:
give the answer two `wait`s, one for what is said while the window is away and one for the rest.
Ask for something (`await window.ask("list_sessions", "session_list")`) before the second goes on:
when that is answered the chat is open, and what is said then is news in every run.
A stop needs a `wait` too, and a kill `j.saved(...)`. A command that writes twice is told in one
message or in two, as the clock has it; `compare` puts such pieces together.

Run a new job thirty times and compare before you say it is steady. What two runs differ in can be
rare: the first six jobs had such places, seen in one run of ten, of thirty, of seventy.

    for i in $(seq 30); do uv run python -m wholejobs my-job --keep /tmp/r/$i; done
    for i in $(seq 2 30); do uv run python -m wholejobs compare /tmp/r/1 /tmp/r/$i; done

## The box

Each job runs in a box of its own (`box.py`): an empty home, its own key store, its own network with
nothing but loopback, its own processes, its own keyring in the kernel. Of the computer it sees
programs, the engine and this folder, all read-only. It cannot reach the real app, its data or any server, so jobs run beside
a TST Desk somebody is using, and beside each other. The home is `/home/person` in every
run, the model's server is `127.0.0.1:4141`, the time zone is UTC.

Ctrl-C, `kill` and a closed terminal end a run at once, with everything in its boxes; so does
`kill -9`. The run's folder in `/tmp` goes, too, but for the jobs that were red and are named with
their recording. Only after `kill -9` it stays: the next run names it at its end, and you can
remove it.

`--watch` writes down every file the engine opens and every address it calls (`engine/files-1.txt`,
with `strace`).

Nothing in this folder imports the engine's code, the jobs neither; `test_runner.py` checks it.
