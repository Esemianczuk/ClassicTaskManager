use super::*;
use crate::dialog::Mode;
use crossterm::event::{MouseButton, MouseEvent, MouseEventKind};
use serde_json::json;

fn fixture() -> V {
    let mut s = json!({
        "uid":1000,"windows":[],"users":[],"services":[],"processes":[
            {"pid":101,"name":"demo","start":102,"user":"demo","uid":1000,"threads":2,"cpu":40.0},
            {"pid":102,"name":"demo","start":103,"user":"demo","uid":1000,"threads":2,"cpu":18.0,"ppid":101},
            {"pid":103,"name":"demo","start":104,"user":"demo","uid":1000,"threads":2,"cpu":65.0,"ppid":102}
        ],
        "mem":{"MemTotal":134217728,"InUse":67108864},"cpu_model":"CPU",
        "cpu_ids":(0..64).collect::<Vec<_>>(),"ghz":vec![4.25;64],"cpu":vec![[22,5];65],
        "temperatures":[{"name":"CPU Tctl","kind":"cpu","celsius":60},{"name":"GPU 0","kind":"gpu","celsius":32}],
        "net":[{"name":"eno1","physical":true},{"name":"lo","physical":false}],
        "net_apps":[
            {"name":"Editor","id":[101,102],"pid":101,"start":102,"rx":1024,"tx":512,"total":1536,"tcp":1},
            {"name":"Browser","id":[102,103],"pid":102,"start":103,"rx":2048,"tx":4096,"total":6144,"tcp":1},
            {"name":"Unattributed","id":["unattributed"],"tcp":1}],
        "net_external":[{"name":"Browser","id":[102,103],"pid":102,"start":103,"rx":0,"tx":512,"total":512}],
        "disks":[{"name":"nvme0n1","model":"Example SSD","capacity":10485760,"temp":86,"busy":1}],
        "gpus":[{"index":0,"name":"Example GPU","temp":32,"processes":{"102":{"gpu":72,"used":65536,"type":"C"}}}]
    });
    s["processes"][2]["command"] = json!("demo --token abc");
    s
}
fn app(page: usize) -> App {
    let mut a = App::new(&Cli::parse_from(["wintop"]));
    a.ascii = false;
    a.basic = false;
    a.mono = false;
    a.tab(page);
    a.apply(fixture());
    a
}
fn render(a: &mut App, w: u16, h: u16) -> Buffer {
    let mut b = Buffer::empty(Rect::new(0, 0, w, h));
    a.frame(&mut b);
    b
}
fn screen(a: &mut App) -> String {
    lines(&render(a, 80, 24))
}
fn keys(a: &mut App, seq: &[&str]) {
    for k in seq {
        a.key(k)
    }
}
fn click(a: &mut App, x: u16, y: u16, right: bool) {
    render(a, 122, 40);
    a.mouse(MouseEvent {
        column: x,
        row: y,
        kind: MouseEventKind::Down(if right {
            MouseButton::Right
        } else {
            MouseButton::Left
        }),
        modifiers: KeyModifiers::NONE,
    });
}

#[test]
#[ignore = "run tests/layout_parity.py to supply Python reference frames"]
fn reference_layout() {
    let data =
        std::fs::read(env::var("WINTOP_REFERENCE").expect("use tests/layout_parity.py")).unwrap();
    let reference: V = serde_json::from_slice(&data).unwrap();
    let mut failed = 0;
    let mut total = 0;
    let mut differences = 0;
    let mut color_diff = 0;
    let mut cells = 0;
    for frame in list(&reference["frames"]) {
        let w = frame["width"].as_u64().unwrap() as u16;
        let h = frame["height"].as_u64().unwrap() as u16;
        let mut a = App::new(&Cli::parse_from(["wintop"]));
        a.mono = false;
        a.basic = false;
        a.page = frame["page"].as_u64().unwrap() as usize;
        a.ascii = frame["ascii"] == true;
        a.opt.logical = frame["logical"] == true;
        for _ in 0..4 {
            a.apply(reference["sample"].clone())
        }
        let buffer = render(&mut a, w, h);
        let actual = lines(&buffer);
        // The legacy tab strip predates the merge control and new hotkeys.
        // Its replacement is checked separately by tab_order_and_layout_popup.
        let strip = 2;
        use ratatui::style::{Color, Modifier};
        for (i, (cell, wanted)) in buffer.content.iter().zip(list(&frame["style"])).enumerate() {
            if i / w as usize == strip {
                continue;
            }
            let expected = (
                Color::Indexed(wanted[0].as_u64().unwrap() as u8),
                Color::Indexed(wanted[1].as_u64().unwrap() as u8),
                wanted[2] == true,
            );
            let got = (cell.fg, cell.bg, cell.modifier.contains(Modifier::BOLD));
            if got != expected {
                if color_diff < 15 {
                    eprintln!(
                        "{} style {}/{}, {:?} expected {:?}, got {:?}",
                        TABS[a.page],
                        i % w as usize,
                        i / w as usize,
                        cell.symbol(),
                        expected,
                        got
                    )
                }
                color_diff += 1;
            }
            cells += 1;
        }
        assert_eq!(actual.lines().count(), h as usize);
        let mut any = false;
        for (line, (got, want)) in actual.lines().zip(list(&frame["lines"])).enumerate() {
            if line == strip {
                continue;
            }
            let wanted = want.as_str().unwrap();
            // Exclude only the live wall clock.
            let norm = |s: &str| {
                s.chars()
                    .enumerate()
                    .map(|(n, c)| {
                        if line == 0 && ((w as usize - 15)..(w as usize - 7)).contains(&n) {
                            ' '
                        } else {
                            c
                        }
                    })
                    .collect::<String>()
            };
            if norm(got) != norm(wanted) {
                if differences < 65 {
                    eprintln!(
                        "{} @ {w}x{h} ASCII={} L{line}\n- {wanted}\n+ {got}",
                        TABS[a.page], a.ascii
                    )
                }
                any = true;
                differences += 1;
            }
            total += 1;
        }
        failed += usize::from(any)
    }
    eprintln!(
        "{failed}/{} screens with differences. {differences}/{total} differing lines.",
        list(&reference["frames"]).len()
    );
    eprintln!("{color_diff} style differences across {cells} cells.");
    assert_eq!(color_diff, 0);
    assert_eq!(failed, 0)
}

#[test]
fn cpu_menu_and_double_click() {
    let mut a = app(PERF);
    click(&mut a, 30, 8, true);
    assert!(screen(&mut a).contains("One Graph Per Logical CPU"));
    keys(&mut a, &["down", "enter"]);
    assert!(a.opt.logical);
    click(&mut a, 30, 8, false);
    click(&mut a, 30, 8, false);
    assert!(a.compact);
    assert!(screen(&mut a).contains("Restore"));
    keys(&mut a, &["esc", "5"]);
    click(&mut a, 30, 8, true);
    assert!(screen(&mut a).contains("Select GPU"))
}
fn hit_area(a: &mut App, target: Hit) -> Area {
    render(a, 122, 40);
    a.hits.iter().find(|(_, hit)| *hit == target).unwrap().0
}
fn click_hit(a: &mut App, target: Hit, right: bool) {
    let pos = hit_area(a, target);
    click(
        a,
        (pos.x + pos.w / 2) as u16,
        (pos.y + pos.h / 2) as u16,
        right,
    );
}

#[test]
fn tab_order_and_layout_popup() {
    let mut a = app(APPS);
    let order = [APPS, PROC, SVC, PERF, GPU, NET, USERS, DISKS];
    for (i, page) in order.into_iter().enumerate() {
        let key = (i + 1).to_string();
        assert_eq!(tab_index(&key).unwrap(), page);
        assert_eq!(tab_index(TABS[page]).unwrap(), page);
        a.key(&key);
        assert_eq!(a.page, page);
        a.key("tab");
        assert_eq!(a.page, order[(i + 1) % 8]);
        a.key("backtab");
        assert_eq!(a.page, page);
    }
    let header = lines(&render(&mut a, 122, 40))
        .lines()
        .nth(2)
        .unwrap()
        .split_whitespace()
        .collect::<String>();
    assert_eq!(
        header,
        "1Applications│2Processes│3Services│4Performance[+]5GPU│6Networking│7Users│8Drives│"
    );
    click_hit(&mut a, Hit::Tab(PERF), false);
    click_hit(&mut a, Hit::Cmd("+"), false);
    let popup = screen(&mut a);
    assert!(popup.contains("Stacked") && popup.contains("Side by side"));
    click_hit(&mut a, Hit::Item(1), false);
    assert_eq!(a.merge, Some(Merge::SideBySide));
    let cpu = hit_area(&mut a, Hit::Plot(PERF));
    let gpu = hit_area(&mut a, Hit::Plot(GPU));
    assert_eq!(cpu.x + cpu.w, gpu.x);
    assert_eq!(cpu.y, gpu.y);
    click_hit(&mut a, Hit::Plot(PERF), true);
    assert!(screen(&mut a).contains("One Graph Per Logical CPU"));
    keys(&mut a, &["down", "enter"]);
    assert!(a.opt.logical);
    click_hit(&mut a, Hit::Plot(GPU), true);
    assert!(screen(&mut a).contains("Select GPU"));
    a.key("esc");
    click_hit(&mut a, Hit::Cmd("+"), false);
    keys(&mut a, &["left", "enter"]);
    assert_eq!(a.merge, Some(Merge::Stacked));
    let cpu = hit_area(&mut a, Hit::Plot(PERF));
    let gpu = hit_area(&mut a, Hit::Plot(GPU));
    assert_eq!(cpu.y + cpu.h, gpu.y);
    assert_eq!(cpu.x, gpu.x);
    click_hit(&mut a, Hit::Sort("pid"), false);
    assert_eq!(a.views[GPU].key, "pid");
    assert_eq!(a.item().unwrap()["pid"], 102);
    click_hit(&mut a, Hit::Cmd("-"), false);
    assert_eq!(a.merge, None);
    assert_eq!(a.page, PERF);
    assert!(a.opt.logical);
    a.key("5");
    assert_eq!(a.item().unwrap()["pid"], 102);
}

#[test]
fn merged_keyboard_navigation_and_resize() {
    for layout in ["stacked", "side-by-side"] {
        let mut a = App::new(&Cli::parse_from(["wintop", "--merge", layout, "--logical"]));
        a.apply(fixture());
        assert!(a.combined());
        for ascii in [false, true] {
            a.ascii = ascii;
            for (w, h) in [(58, 16), (80, 24), (122, 40), (224, 52)] {
                let out = lines(&render(&mut a, w, h));
                assert!(!ascii || out.is_ascii());
                assert!(out.lines().all(|line| line.width() <= w as usize));
                let unit = if ascii { "C" } else { "°C" };
                for t in [32, 60] {
                    assert_eq!(
                        out.matches(&format!("{t}{unit}")).count(),
                        1,
                        "{w}x{h} {layout}"
                    );
                }
                assert!(out.contains("[-]") && out.contains("5 GPU"));
                assert!(out.contains("demo"));
            }
        }
        keys(&mut a, &["z", "c", "k"]);
        assert!(a.compact && a.combined() && !a.opt.logical && a.opt.kernel);
        keys(&mut a, &["esc", "tab"]);
        assert_eq!(a.page, NET);
        a.key("backtab");
        assert!(a.combined());
        a.key("backtab");
        assert_eq!(a.page, SVC);
        a.key("tab");
        assert!(a.combined());
        keys(&mut a, &["5", "-"]);
        assert_eq!(a.merge, None);
        assert_eq!(a.page, GPU);
        keys(&mut a, &["+", "esc"]);
        assert_eq!(a.merge, None);
    }
}

#[test]
fn combined_handles_missing_and_unified_devices() {
    let mut a = app(PERF);
    let mut sample = fixture();
    sample["gpus"] = json!([]);
    sample["temperatures"] = json!([]);
    a.apply(sample.clone());
    keys(&mut a, &["+", "right", "enter"]);
    let out = screen(&mut a);
    assert!(out.contains("No GPU data available.") && out.contains("CPU 22%"));
    assert!(!out.contains("°C") && !out.contains("demo"));
    sample["gpus"] = json!([{"name":"Apple GPU", "index":0, "shared_memory":true, "gpu":22, "used":67108864, "processes":{}}]);
    a.apply(sample);
    let out = screen(&mut a);
    assert!(out.contains("Unified 64.0 MB"));
    assert!(!out.contains("VRAM") && !out.contains("End Process"));
}
#[test]
fn sort_select_and_reuse() {
    let mut a = app(PROC);
    assert!(a.item().is_none());
    a.key("down");
    assert_eq!(a.item().unwrap()["pid"], 103);
    keys(&mut a, &["s", "enter"]);
    assert_eq!(a.views[PROC].pos, Some(2));
    let mut s = fixture();
    s["processes"][2]["start"] = json!(4321);
    a.apply(s);
    assert!(a.item().is_none());
    a.key("delete");
    assert!(a.popup.is_none())
}
#[test]
fn filter_edit_and_clear() {
    let mut a = app(PROC);
    keys(
        &mut a,
        &[
            "/",
            "p",
            "i",
            "d",
            ":",
            "1",
            "2",
            "2",
            "left",
            "backspace",
            "0",
            "enter",
        ],
    );
    assert_eq!(a.views[PROC].query, "pid:102");
    assert_eq!(a.item().unwrap()["pid"], 102);
    a.key("esc");
    assert_eq!(a.views[PROC].rows.len(), 3)
}
#[test]
fn destructive_confirmations_mask_commands_and_cancel_by_default() {
    let mut a = app(PROC);
    keys(&mut a, &["down", "delete"]);
    let dialog = a.popup.as_ref().unwrap();
    assert!(matches!(dialog.mode, Mode::Confirm(..)));
    assert_eq!(dialog.pos, 0);
    let out = screen(&mut a);
    assert!(out.contains("[hidden]") && !out.contains("abc"));
    click(&mut a, 50, 2, false);
    assert_eq!(a.page, PROC);
    a.key("enter");
    assert!(a.popup.is_none());
    assert_eq!(a.running, 0);
    a.key("5");
    a.key("delete");
    assert!(screen(&mut a).contains("GPU work"));
    a.key("esc");
    assert_eq!(a.running, 0)
}
#[test]
fn live_tree_preserves_identity() {
    let mut a = app(PROC);
    keys(&mut a, &["down", "t"]);
    assert!(screen(&mut a).contains("Process Tree"));
    let mut s = fixture();
    s["processes"][2]["start"] = json!(510);
    a.apply(s);
    assert!(screen(&mut a).contains("exited"));
    a.key("enter");
    assert_eq!(a.running, 0);
}
#[test]
fn column_dialog_apply_and_cancel() {
    let mut a = app(PROC);
    let cols = a.views[PROC].columns.clone();
    keys(&mut a, &["f8", " ", "esc"]);
    assert_eq!(a.views[PROC].columns, cols);
    keys(&mut a, &["f8", " ", "enter"]);
    assert_eq!(a.views[PROC].columns, cols[1..])
}
#[test]
fn network_scope_and_pid_navigation() {
    let mut a = app(NET);
    assert!(a.item().is_none());
    assert!(screen(&mut a).contains("All Applications"));
    a.key("down");
    assert_eq!(a.item().unwrap()["pid"], 102);
    a.key("n");
    assert_eq!(a.page, ADAPTERS);
    assert_eq!(a.views[ADAPTERS].rows.len(), 1);
    a.key("virtual");
    assert_eq!(a.views[ADAPTERS].rows.len(), 2);
    keys(&mut a, &["n", "l"]);
    assert_eq!(a.item().unwrap()["tx"], 512);
    a.key("j");
    assert_eq!(a.page, PROC);
    assert_eq!(a.item().unwrap()["pid"], 102)
}
#[test]
fn temperatures_disappear() {
    let mut a = app(PERF);
    assert!(screen(&mut a).contains("CPU 60°C"));
    a.key("h");
    assert!(screen(&mut a).contains("CPU Tctl"));
    let mut s = fixture();
    s["temperatures"] = json!([]);
    s["disks"][0]["temp"] = V::Null;
    a.apply(s);
    assert!(!screen(&mut a).contains("CPU Tctl"));
    keys(&mut a, &["esc", "8"]);
    assert!(!screen(&mut a).contains("Temp"))
}
#[test]
fn ascii_and_utf8_bounds() {
    let mut a = app(PROC);
    for ascii in [true, false] {
        a.ascii = ascii;
        for (w, h) in [(58, 16), (80, 24), (122, 40), (224, 52)] {
            for page in 0..9 {
                a.tab(page);
                for key in ["", "v", "esc", "?", "esc", "z", "esc"] {
                    a.key(key);
                    let s = lines(&render(&mut a, w, h));
                    assert_eq!(s.lines().count(), h as usize);
                    assert!(s.lines().all(|line| line.width() <= w as usize));
                    assert!(!ascii || s.is_ascii());
                }
            }
        }
    }
}

#[test]
fn unified_memory_has_no_fictional_vram_capacity() {
    let mut a = App::new(&Cli::parse_from(["wintop", "--tab", "gpu"]));
    let mut sample = fixture();
    sample["platform"] = json!("macos");
    sample["disks"][0]["busy"] = V::Null;
    sample["gpus"] = json!([{"name":"Shared GPU", "index":0, "shared_memory":true, "gpu":22, "used":67108864, "processes":{}}]);
    sample["cpu"] = json!(vec![(24, V::Null); 65]);
    a.apply(sample);
    let out = lines(&render(&mut a, 120, 36));
    assert!(out.contains("Memory scale") && out.contains("Unified Memory 64.0 MB"));
    for missing in [
        "Video Encode",
        "Video Decode",
        "Fan ",
        "Driver ",
        "End Process",
    ] {
        assert!(!out.contains(missing), "{missing}")
    }
    a.key("4");
    let out = lines(&render(&mut a, 120, 36));
    assert!(out.contains("Reported 4.25 GHz") && !out.contains("Kernel Times"));
    assert!(!out.contains("I/O PSI") && !out.contains("Kernel Memory"));
    a.key("8");
    let out = lines(&render(&mut a, 120, 36));
    assert!(!out.contains("Active") && !out.contains("Queue"));
}

#[test]
fn win32_menu_exposes_resume_and_close_without_sigterm() {
    let mut a = app(PROC);
    a.s["platform"] = json!("windows");
    keys(&mut a, &["down", "f9"]);
    let d = a.popup.as_ref().unwrap();
    let labels: Vec<_> = d.items.iter().map(|(label, _)| label.as_str()).collect();
    assert!(labels.contains(&"Suspend") && labels.contains(&"Resume"));
    assert!(labels.iter().any(|label| label.contains("WM_CLOSE")));
    assert!(!labels.iter().any(|label| label.contains("SIGTERM")));
}

#[test]
fn service_and_session_confirmations_preserve_original_identity() {
    let mut s = fixture();
    s["services"] =
        json!([{"name":"test","scope":"System","unit":"test.service","active":"active","pid":731}]);
    s["users"] = json!([{"name":"demo","sid":"2","leader":734,"started":2042}]);
    let mut a = App::new(&Cli::parse_from(["wintop", "--tab", "services"]));
    a.apply(s.clone());
    keys(&mut a, &["f9", "down", "enter"]);
    s["services"][0]["pid"] = json!(842);
    a.apply(s.clone());
    let Mode::Confirm(_, r) = &a.popup.as_ref().unwrap().mode else {
        panic!("expected confirmation")
    };
    assert_eq!(r["action"], "stop");
    assert_eq!(r["unit"], "test.service");
    assert_eq!(r["pid"], 731);
    keys(&mut a, &["esc", "7", "f9", "down", "down", "enter"]);
    s["users"][0]["leader"] = json!(1280);
    a.apply(s);
    let Mode::Confirm(_, r) = &a.popup.as_ref().unwrap().mode else {
        panic!("expected confirmation")
    };
    assert_eq!(r["action"], "lock-session");
    assert_eq!(r["leader"], 734);
    assert_eq!(r["started"], 2042);
    assert_eq!(a.running, 0);
}
