//! An engine that outlives its window (TD-5603): who looks after it, how it
//! ends, and what becomes of one of another version. The engine is a stand-in
//! process ([`super::stand_in`]) with the faces agreed with `core/tstd`.

use std::path::Path;
use std::time::{Duration, Instant};

use tokio::process::Command;

use super::keeper::Keeper;
use super::replace::VERSION;
use super::stand_in::{
    connected, crashed_window, last, quit, send_a_message, states, until, Folder, ENGINE,
};
use super::{pid_is_alive, spawn_daemon_with, AtStake};

#[tokio::test]
async fn the_next_window_finds_the_running_engine_and_looks_after_it() {
    let folder = Folder::new();
    folder.write("work", "2");
    let mut left = folder.engine(VERSION, Some(crashed_window()), true).await;
    let pid = left.id().unwrap();

    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    assert_eq!(window.child_pid(), Some(pid));
    assert_eq!(last(&told)["shared"], false);
    assert_eq!(window.work_at_stake().await, AtStake::Agents(2));
    assert_eq!(folder.heard("start").len(), 1, "a second engine");

    quit(&window).await;
    assert!(left.wait().await.unwrap().success());
    let asked = folder.heard("shutdown");
    assert_eq!(asked.len(), 1);
    assert!(
        asked[0].get("stop_work").is_none(),
        "its work goes on later"
    );
}

/// It is watched as one of its own: started again when it dies.
#[tokio::test]
async fn an_engine_that_was_taken_over_is_started_again_when_it_dies() {
    let folder = Folder::new();
    folder.write("work", "1");
    let mut left = folder.engine(VERSION, Some(crashed_window()), true).await;
    let pid = left.id().unwrap();
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;

    left.kill().await.unwrap();
    until("the next engine", || connected(&told) == 2).await;
    assert!(window.child_pid().is_some_and(|next| next != pid));
    assert!(states(&told).contains(&"crashed".to_string()));
    quit(&window).await;
}

#[tokio::test]
async fn a_second_window_takes_over_once_the_first_is_gone() {
    let folder = Folder::new();
    folder.write("work", "1");
    let first = Keeper::take(&folder.0).unwrap();
    let mut engine = folder.engine(VERSION, Some(std::process::id()), true).await;
    let (second, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    assert_eq!(second.child_pid(), None);
    assert_eq!(last(&told)["shared"], true);

    drop(first);
    until("it was taken over", || second.child_pid().is_some()).await;
    until("the windows know", || last(&told)["shared"] == false).await;
    assert_eq!(states(&told), ["starting", "connected", "connected"]);
    quit(&second).await;
    assert!(engine.wait().await.unwrap().success());
}

/// The window that starts an engine has it, also when a second one looks.
#[tokio::test]
async fn a_second_window_leaves_the_engine_of_a_living_one_alone() {
    let folder = Folder::new();
    let (first, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    let (second, told) = folder.window();
    until("attached", || connected(&told) == 1).await;
    // Longer than it waits before it takes over.
    tokio::time::sleep(Duration::from_secs(8)).await;
    assert_eq!(second.child_pid(), None);
    quit(&second).await;
    assert!(folder.heard("shutdown").is_empty());
    let pid = first.child_pid().unwrap();
    assert!(pid_is_alive(pid));
    quit(&first).await;
    assert!(!pid_is_alive(pid));
}

#[tokio::test]
async fn stop_everything_says_that_nothing_goes_on_later() {
    for left_behind in [false, true] {
        let folder = Folder::new();
        folder.write("work", "2");
        let _left = match left_behind {
            true => Some(folder.engine(VERSION, Some(crashed_window()), true).await),
            false => None,
        };
        let (window, told) = folder.window();
        until("connected", || connected(&told) == 1).await;
        window.stop_everything();
        window.wait_for_done().await;
        let asked = folder.heard("shutdown");
        assert_eq!(asked.len(), 1);
        assert_eq!(asked[0]["stop_work"], true, "left behind: {left_behind}");
    }
}

/// The app is quit in its first moment, and the engine that a crashed window
/// left is still being greeted. The app went, and that engine worked on
/// without a window.
#[tokio::test]
async fn a_quit_reaches_the_engine_that_is_being_greeted() {
    for everything in [false, true] {
        let folder = Folder::new();
        folder.write("work", "2");
        let mut left = folder.engine(VERSION, Some(crashed_window()), true).await;
        let (window, told) = folder.window();
        assert_eq!(connected(&told), 0);
        match everything {
            true => window.stop_everything(),
            false => window.request_shutdown(),
        }
        window.wait_for_done().await;
        let ended = left.try_wait().unwrap();
        assert!(ended.is_some(), "it goes on, everything: {everything}");
        let asked = folder.heard("shutdown");
        assert_eq!(asked.len(), 1);
        assert_eq!(asked[0]["stop_work"] == true, everything);
        assert_eq!(folder.heard("start").len(), 1, "a second engine");
    }
}

/// No question was asked then either.
#[tokio::test]
async fn the_engine_that_is_being_greeted_is_asked_what_it_does() {
    let folder = Folder::new();
    folder.write("work", "2");
    let _left = folder.engine(VERSION, Some(crashed_window()), true).await;
    let (window, told) = folder.window();
    assert_eq!(connected(&told), 0);
    assert_eq!(window.work_at_stake().await, AtStake::Agents(2));
    quit(&window).await;
}

/// What was at work when the last engine ended goes on with the next one. So
/// one that is only starting is told, and one is started when there is none.
#[tokio::test]
async fn stop_everything_reaches_an_engine_that_starts_or_is_down() {
    for down in [false, true] {
        let folder = Folder::new();
        folder.write("work", "2");
        let (window, told) = folder.window();
        if down {
            until("connected", || connected(&told) == 1).await;
            let pid = window.child_pid().unwrap() as i32;
            // SAFETY: a signal to a process this test started.
            unsafe { libc::kill(pid, libc::SIGKILL) };
            until("down", || last(&told)["state"] == "crashed").await;
        } else {
            until("starting", || last(&told)["state"] == "starting").await;
        }
        assert!(!window.quit_waits_for_a_start());
        window.stop_everything();
        assert!(window.quit_waits_for_a_start(), "the app goes before it");
        window.wait_for_done().await;
        let asked = folder.heard("shutdown");
        assert_eq!(asked.len(), 1, "down: {down}, told {:?}", states(&told));
        assert_eq!(asked[0]["stop_work"], true);
        assert_eq!(folder.heard("start").len(), 1 + usize::from(down));
        assert_eq!(folder.heard("end").len(), 1, "it was left alone");
    }
}

/// An engine that can't be started must not keep the app.
#[tokio::test]
async fn stop_everything_tries_a_broken_engine_once() {
    let folder = Folder::new();
    let log = r#"echo >> "$3/tried"; exit 1"#;
    let (window, told) = folder.window_with(&["sh", "-c", log, "sh"]);
    until("down", || last(&told)["restart"] == 4).await;
    let tried = || {
        std::fs::read_to_string(folder.0.join("tried"))
            .unwrap()
            .lines()
            .count()
    };
    assert!(window.does_not_come_back());
    assert_eq!(tried(), 4);
    window.stop_everything();
    window.wait_for_done().await;
    assert_eq!(tried(), 5);
}

/// Windows: a starting engine hears nothing, so it was left alone, "it ends by
/// itself once the app is gone". One with `--outlive` doesn't, when there are
/// open turns to go on with.
#[tokio::test]
async fn where_a_start_cannot_be_dropped_a_quit_waits_for_it() {
    for windows in [true, false] {
        let folder = Folder::new();
        folder.write("work", "1");
        // As long as unpacking takes, and no signal is heard meanwhile.
        let run = r#"echo > "$4/begun"; sleep 1; exec python3 "$0" "$@""#;
        let engine = ["sh", "-c", run, ENGINE, VERSION];
        let (window, _) = folder.window_as_on(windows, &engine);
        until("a start", || folder.0.join("begun").exists()).await;
        assert_eq!(window.quit_waits_for_a_start(), windows);
        let asked = Instant::now();
        quit(&window).await;
        // Elsewhere it is dropped at once, and never comes to listen.
        assert_eq!(asked.elapsed() > Duration::from_millis(600), windows);
        tokio::time::sleep(Duration::from_secs(2)).await;
        let times = usize::from(windows);
        assert_eq!(folder.heard("start").len(), times);
        assert_eq!(folder.heard("shutdown").len(), times);
        assert_eq!(folder.heard("end").len(), times, "it was left alone");
    }
}

/// `tst` started it, so a plain quit leaves it; "everything" means it too.
#[tokio::test]
async fn stop_everything_ends_an_engine_that_nobody_else_has() {
    for everything in [false, true] {
        let folder = Folder::new();
        let mut engine = folder.engine(VERSION, None, false).await;
        let (window, told) = folder.window();
        until("connected", || connected(&told) == 1).await;
        assert_eq!(window.child_pid(), None);
        match everything {
            true => window.stop_everything(),
            false => window.request_shutdown(),
        }
        window.wait_for_done().await;
        assert_eq!(engine.try_wait().unwrap().is_some(), everything);
        assert_eq!(folder.heard("shutdown").len(), usize::from(everything));
    }
}

/// The engine of today, and any from before TD-5603.
#[tokio::test]
async fn an_engine_that_does_not_know_the_option_is_started_without_it() {
    let folder = Folder::new();
    let engine = ["python3", ENGINE, "-", "--refuses-outlive"];
    let (window, told) = folder.window_with(&engine);
    until("connected", || connected(&told) == 1).await;
    assert_eq!(states(&told), ["starting", "starting", "connected"]);
    assert_eq!(folder.heard("start")[0]["outlive"], false);
    // Known from now on.
    window.start_again();
    until("a second engine", || connected(&told) == 2).await;
    assert_eq!(states(&told)[3..], ["starting", "starting", "connected"]);
    quit(&window).await;
}

/// A packaged engine is two processes, and the port file names the second.
#[tokio::test]
async fn a_packaged_engine_is_taken_over_with_the_process_before_it() {
    let folder = Folder::new();
    folder.write("work", "1");
    let gone = crashed_window().to_string();
    let run = format!(
        r#"python3 '{ENGINE}' {VERSION} --data-dir "$0" --parent-pid {gone} --outlive; echo > "$0/tidied""#
    );
    let mut first = Command::new("sh")
        .args(["-c", &run])
        .arg(&folder.0)
        .process_group(0)
        .kill_on_drop(true)
        .spawn()
        .unwrap();
    let (window, told) = {
        until("an engine", || folder.0.join("port.json").exists()).await;
        folder.window()
    };
    until("connected", || connected(&told) == 1).await;
    assert_eq!(window.child_pid(), first.id());
    let engine = folder.heard("start")[0]["pid"].as_u64().unwrap() as u32;
    assert_ne!(Some(engine), first.id());
    // The first one may tidy up after the second: 90 MB of unpacked files.
    quit(&window).await;
    assert!(folder.0.join("tidied").exists());
    assert!(first.wait().await.unwrap().success());
}

#[tokio::test]
async fn an_engine_of_another_version_gives_way_between_two_steps() {
    let folder = Folder::new();
    folder.write("work", "1");
    folder.write("step", "npm test");
    let mut old = folder.engine("0.0.1", Some(crashed_window()), true).await;
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    until("asked", || !folder.heard("drain").is_empty()).await;
    tokio::time::sleep(Duration::from_millis(500)).await;
    assert!(
        folder.heard("shutdown").is_empty(),
        "in the middle of a step"
    );

    std::fs::remove_file(folder.0.join("step")).unwrap();
    until("the new engine", || connected(&told) == 2).await;
    assert!(old.wait().await.unwrap().success());
    assert_eq!(folder.heard("drain")[0]["between_steps"], true);
    assert!(folder.heard("shutdown")[0].get("stop_work").is_none());
    let engine = window.conn_info().unwrap();
    assert_eq!(engine.engine_version.as_deref(), Some(VERSION));
    // One after the other, and the work was left for the new one.
    let order: Vec<_> = std::fs::read_to_string(folder.0.join("heard"))
        .unwrap()
        .lines()
        .filter_map(|line| {
            let line: serde_json::Value = serde_json::from_str(line).unwrap();
            let what = line["what"].as_str().unwrap().to_string();
            ["start", "end"].contains(&&*what).then_some(what)
        })
        .collect();
    assert_eq!(order, ["start", "end", "start"]);
    assert_eq!(window.work_at_stake().await, AtStake::Agents(1));
    quit(&window).await;
}

/// The person only opened the app. While one chat ran a test suite of an hour,
/// each message to another one was refused, "send it again in a few seconds".
#[tokio::test]
async fn an_engine_that_makes_room_takes_messages_between_its_tries() {
    let folder = Folder::new();
    folder.write("work", "1");
    folder.write("step", "an hour of tests");
    let _old = folder.engine("0.0.1", Some(crashed_window()), true).await;
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    until("a first try", || !folder.heard("drain").is_empty()).await;

    let began = Instant::now();
    let mut answers = Vec::new();
    while began.elapsed() < Duration::from_secs(24) {
        answers.push(send_a_message(&window).await["type"] == "taken");
        tokio::time::sleep(Duration::from_millis(250)).await;
    }
    let refused = answers.iter().filter(|taken| !**taken).count();
    let longest = answers.split(|taken| *taken).map(<[bool]>::len).max();
    println!(
        "{refused} of {} refused, {longest:?} in a row",
        answers.len()
    );
    // "In a few seconds", and it is tried again and again.
    assert!(longest.unwrap() * 250 < 5000, "{answers:?}");
    assert!(folder.heard("shutdown").is_empty());
    let tries = folder.heard("drain");
    let tries = tries.iter().filter(|ask| ask["between_steps"] == true);
    assert!(tries.count() > 1);
    quit(&window).await;
}

/// An engine from before TD-5603 can't go on with a turn. `tst` started this
/// one, so no window has it.
#[tokio::test]
async fn an_older_engine_gives_way_when_its_work_is_done() {
    let folder = Folder::new();
    folder.write("work", "1");
    let mut old = folder.engine("-", None, false).await;
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    until("looked twice", || folder.heard("list_sessions").len() > 1).await;
    assert!(folder.heard("shutdown").is_empty());
    assert!(folder.heard("drain").is_empty(), "messages were held back");

    folder.write("work", "0");
    until("the new engine", || connected(&told) == 2).await;
    assert!(old.wait().await.unwrap().success());
    assert!(window.child_pid().is_some());
    // No turn may begin between the last look and its end.
    let held = folder.heard("drain");
    assert_eq!(held.len(), 1);
    assert_eq!(held[0]["timeout_s"], 0);
    assert!(held[0]["hold_s"].as_u64().unwrap() > 0);
    quit(&window).await;
}

/// A turn begins between the last look and the hold.
#[tokio::test]
async fn an_older_engine_keeps_a_turn_that_begins_at_the_last_moment() {
    let folder = Folder::new();
    folder.write("late", "1");
    let mut old = folder.engine("-", None, false).await;
    let (window, told) = folder.window();
    until("held and let go", || folder.heard("drain").len() == 2).await;
    assert!(folder.heard("shutdown").is_empty(), "it was cut off");
    assert_eq!(send_a_message(&window).await["type"], "taken");

    folder.write("work", "0");
    until("the new engine", || connected(&told) == 2).await;
    assert!(old.wait().await.unwrap().success());
    quit(&window).await;
}

/// That window would start the same engine again.
#[tokio::test]
async fn an_older_engine_of_a_living_window_is_left_alone() {
    let folder = Folder::new();
    let mut old = folder.engine("-", Some(std::process::id()), false).await;
    let (window, told) = folder.window();
    until("connected", || connected(&told) == 1).await;
    tokio::time::sleep(Duration::from_secs(12)).await;
    assert!(old.try_wait().unwrap().is_none());
    assert!(folder.heard("shutdown").is_empty() && folder.heard("drain").is_empty());
    quit(&window).await;
    assert!(old.try_wait().unwrap().is_none());
}

/// The app is opened again in the moment in which the engine it left ends.
#[tokio::test]
async fn an_engine_that_is_just_ending_makes_room_for_one() {
    let folder = Folder::new();
    let mut old = folder.engine(VERSION, Some(std::process::id()), true).await;
    // SAFETY: a signal to a process this test started.
    unsafe { libc::kill(old.id().unwrap() as i32, libc::SIGTERM) };
    let (window, told) = folder.window();
    until("connected", || connected(&told) > 0).await;
    until("its own", || window.child_pid().is_some()).await;
    assert!(old.wait().await.unwrap().success());
    assert_eq!(folder.heard("start").len(), 2);
    quit(&window).await;
}

/// An AppImage's folder is there for as long as somebody holds the file that
/// its first process left open. The engine must inherit it.
#[tokio::test]
async fn the_engine_keeps_the_files_open_that_the_app_was_started_with() {
    use std::os::fd::{AsRawFd, FromRawFd};
    let folder = Folder::new();
    let file = std::fs::File::create(folder.0.join("mount")).unwrap();
    // SAFETY: a copy without close-on-exec, owned by the next line.
    let left_open = unsafe { libc::dup(file.as_raw_fd()) };
    let _owned = unsafe { std::fs::File::from_raw_fd(left_open) };
    let look = format!(r#"readlink /proc/self/fd/{left_open} > "$1/seen""#);
    let argv = ["/bin/sh", "-c", &look].map(String::from);
    let mut engine = spawn_daemon_with(&folder.0, &argv).unwrap();
    engine.wait().await.unwrap();
    if cfg!(target_os = "linux") {
        let seen = std::fs::read_to_string(folder.0.join("seen")).unwrap();
        assert_eq!(Path::new(seen.trim()), folder.0.join("mount"));
    }
}

/// A test that failed left its engine as a process for ever: the folder was
/// gone, and with it the thread that ends the engine.
#[tokio::test]
async fn a_stand_in_engine_ends_with_the_folder_of_its_test() {
    for window in [Some(std::process::id()), None] {
        let folder = Folder::new();
        folder.write("work", "1");
        let mut engine = folder.engine(VERSION, window, true).await;
        drop(folder);
        let ended = tokio::time::timeout(Duration::from_secs(10), engine.wait()).await;
        assert!(ended.expect("it stays").unwrap().success());
    }
}
