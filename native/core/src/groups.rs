//! One pass through verified process trees, followed by socket attribution.
use serde_json::{json, Value as V};
use std::collections::{HashMap as Map, HashSet as Set, VecDeque};
fn sum<'a>(rows: impl Iterator<Item = &'a V>, field: &str) -> Option<f64> {
    rows.filter_map(|x| x[field].as_f64()).reduce(|a, b| a + b)
}
pub(crate) fn merge(data: &mut V, devices: &mut [V], sockets: Vec<V>) {
    let mut tasks = data["processes"].take();
    let ps = tasks.as_array_mut().unwrap();
    let mut idx = Map::new();
    let mut conflicts = Set::new();
    for (i, p) in ps.iter().enumerate() {
        let Some(pid) = p["pid"].as_u64() else {
            continue;
        };
        if pid == 0
            || !p["start"].is_u64()
            || p["kernel"] == true
            || matches!(p["state"].as_str(), Some("X" | "Z" | "x"))
        {
            continue;
        }
        if idx.insert(pid, i).is_some() {
            conflicts.insert(pid);
        }
    }
    for id in conflicts {
        idx.remove(&id);
    }
    let multi = devices.len() > 1;
    for gpu in devices {
        let no = gpu["index"].clone();
        if let Some(clients) = gpu["processes"].as_object_mut() {
            for (pid, row) in clients {
                let Some(i) = pid.parse::<u64>().ok().and_then(|id| idx.get(&id)) else {
                    continue;
                };
                let task = &mut ps[*i];
                row["name"] = task["name"].clone();
                if let Some(used) = row["used"].as_u64() {
                    task["vram"] = json!(task["vram"].as_u64().unwrap_or(0).saturating_add(used))
                }
                if let Some(n) = row["gpu"].as_u64() {
                    task["gpu"] = json!(n.max(task["gpu"].as_u64().unwrap_or(0)))
                }
                let kind = row["type"].as_str().unwrap_or_default();
                let label = if multi {
                    format!("{no} {kind}")
                } else {
                    kind.into()
                };
                task["engine"] = json!(match task["engine"].as_str() {
                    Some(a) if !a.is_empty() => format!("{a}, {label}"),
                    _ => label,
                });
            }
        }
    }
    let mut windows = data["windows"].take();
    let wins = windows.as_array_mut().unwrap();
    let mut owners: Map<u64, Set<String>> = Map::new();
    for w in wins.iter_mut() {
        let id = w["pid"].as_u64().unwrap_or_default();
        if w["verified"] == true && idx.get(&id).is_some_and(|i| ps[*i]["start"] == w["start"]) {
            let labels = owners.entry(id).or_default();
            if let Some(c) = w["app"].as_str().filter(|s| !s.is_empty()) {
                labels.insert(c.to_lowercase());
            }
        } else {
            w["verified"] = json!(false);
            w["usage_tip"] = json!("Window owner could not be verified.");
        }
    }
    let mut children: Map<u64, Vec<u64>> = Map::new();
    let mut queue = VecDeque::new();
    for (&pid, &i) in &idx {
        let p = ps[i]["ppid"].as_u64().unwrap_or(0);
        if p != pid
            && idx
                .get(&p)
                .is_some_and(|&j| ps[j]["start"].as_u64() <= ps[i]["start"].as_u64())
        {
            children.entry(p).or_default().push(pid)
        } else {
            queue.push_back((pid, None::<u64>))
        }
    }
    let mut members = Map::new();
    let mut groups: Map<u64, Vec<&V>> = Map::new();
    while let Some((pid, mut root)) = queue.pop_front() {
        let p = &ps[idx[&pid]];
        if let Some(labels) = owners.get(&pid) {
            let same = root.is_some_and(|r| {
                let parent = &ps[idx[&r]];
                let other = &owners[&r];
                p["exe"].as_str().is_some_and(|s| !s.is_empty())
                    && p["exe"] == parent["exe"]
                    && ["uid", "session"]
                        .iter()
                        .all(|k| p[*k].is_null() || parent[*k].is_null() || p[*k] == parent[*k])
                    && (labels.is_empty() || other.is_empty() || !labels.is_disjoint(other))
            });
            if !same {
                root = Some(pid)
            }
        }
        if let Some(r) = root {
            members.insert(pid, r);
            groups.entry(r).or_default().push(p);
        }
        if let Some(kids) = children.get(&pid) {
            queue.extend(kids.iter().map(|id| (*id, root)))
        }
    }
    for &id in owners.keys() {
        if let std::collections::hash_map::Entry::Vacant(e) = members.entry(id) {
            e.insert(id);
            groups.insert(id, vec![&ps[idx[&id]]]);
        }
    }
    let mut names = Map::new();
    for w in wins.iter_mut().filter(|w| w["verified"] == true) {
        let id = w["pid"].as_u64().unwrap();
        let root = members[&id];
        let rows = &groups[&root];
        if root == id {
            if let Some(name) = w["app"].as_str().filter(|s| !s.is_empty()) {
                names.entry(id).or_insert_with(|| name.to_owned());
            }
        }
        w["root_pid"] = json!(root);
        w["root_start"] = ps[idx[&root]]["start"].clone();
        w["members"] = json!(rows.len());
        let mut missing = vec![];
        for k in ["cpu", "gpu", "rss", "vram"] {
            let observed = rows.iter().filter(|r| r[k].is_number()).count();
            let eligible = rows
                .iter()
                .filter(|r| {
                    !matches!(k, "gpu" | "vram")
                        || !r["engine"].is_null()
                        || !r["vram"].is_null()
                        || !r["gpu"].is_null()
                })
                .count();
            if observed > 0 && observed < eligible {
                missing.push(format!("{k} {observed}/{eligible}"))
            }
            let v = sum(rows.iter().copied(), k);
            w[k] = if matches!(k, "cpu" | "gpu") {
                json!(v.map(|n| n.min(100.0)))
            } else {
                json!(v.map(|n| n as u64))
            };
        }
        let mut tip=format!("Process {root} and {} descendants. Group totals repeat on shared windows. Shared pages can count more than once. GPU is summed SM activity capped at 100%.",rows.len()-1);
        if !missing.is_empty() {
            tip += &format!(" Partial readings for {}.", missing.join(", "));
        }
        w["usage_tip"] = json!(tip);
    }
    let mut buckets: Map<Option<u64>, Vec<&V>> = Map::new();
    let mut seen = Set::new();
    for s in &sockets {
        if !s["key"].is_null() && !seen.insert(&s["key"]) {
            continue;
        }
        let roots: Set<_> = s["owners"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|o| {
                let pid = o[0].as_u64()?;
                (ps[*idx.get(&pid)?]["start"] == o[1]).then(|| *members.get(&pid).unwrap_or(&pid))
            })
            .collect();
        let root = if roots.len() == 1 {
            roots.into_iter().next().flatten()
        } else {
            None
        };
        buckets.entry(root).or_default().push(s);
    }
    for (field, external) in [("net_apps", false), ("net_external", true)] {
        let mut rows = Vec::new();
        for (&root, bucket) in &buckets {
            let group: Vec<_> = bucket
                .iter()
                .copied()
                .filter(|s| !(external && s["local"] == true))
                .collect();
            if group.is_empty() {
                continue;
            }
            let tcp: Vec<_> = group
                .iter()
                .copied()
                .filter(|s| s["protocol"] == "TCP" && s["listening"] != true)
                .collect();
            let rx = sum(tcp.iter().copied(), "rx");
            let tx = sum(tcp.iter().copied(), "tx");
            let owners = group
                .iter()
                .flat_map(|s| s["owners"].as_array().into_iter().flatten())
                .collect::<Set<_>>();
            let p = root.map(|id| &ps[idx[&id]]).unwrap_or(&V::Null);
            let name = root
                .and_then(|r| names.get(&r).map(String::as_str))
                .or_else(|| p["name"].as_str())
                .unwrap_or("Unattributed");
            rows.push(json!({"id":if root.is_none(){json!(["unattributed"])}else{json!([root,p["start"]])},
                "name":name,"pid":root,"start":p["start"],"user":p["user"],"rx":rx,"tx":tx,"total":rx.zip(tx).map(|(a,b)|a+b),
                "tcp":tcp.len(),"listeners":group.iter().filter(|s|s["protocol"]=="TCP"&&s["listening"]==true).count(),
                "udp":group.iter().filter(|s|s["protocol"]=="UDP").count(),"members":root.map(|_|owners.len()),
                "sent":sum(tcp.iter().copied(),"sent"),"received":sum(tcp.iter().copied(),"received")}));
        }
        rows.sort_by_key(|r| r["pid"].as_u64());
        data[field] = V::Array(rows);
    }
    data["windows"] = windows;
    data["processes"] = tasks;
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn separate_apps_same_socket_and_stale_owner() {
        let mut d = json!({"processes":[{"pid":1,"start":10,"rss":5},{"pid":2,"ppid":1,"start":12,"rss":3},{"pid":3,"ppid":1,"start":13,"rss":7}],"windows":[{"pid":1,"start":10,"verified":true},{"pid":3,"start":13,"verified":true}]});
        let socket = json!({"key":[1,2],"protocol":"TCP","owners":[[1,10],[2,12]],"rx":3,"tx":7,"local":true});
        merge(
            &mut d,
            &mut [],
            vec![
                socket.clone(),
                socket,
                json!({"key":[1,3],"owners":[[2,9]],"protocol":"UDP"}),
            ],
        );
        assert_eq!(d["windows"][0]["rss"], 8);
        assert_eq!(d["net_apps"][1]["total"], 10.);
        assert_eq!(d["net_external"][0]["name"], "Unattributed");
    }
}
