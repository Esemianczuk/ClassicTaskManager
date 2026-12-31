//! PhysicalDisk counters are read through PDH. No raw sector access, SMART
//! commands, or enabling/disabling system counters. Query device metadata
//! only when Windows reports that the device is powered on.
use serde_json::{json, Value as V};
use std::{
    cell::RefCell,
    collections::{BTreeMap, HashMap},
    mem::{offset_of, size_of},
    ptr::{null, null_mut},
    time::{Duration, Instant},
};
use windows_sys::Win32::{
    Foundation::{CloseHandle, HANDLE, INVALID_HANDLE_VALUE},
    Storage::FileSystem::*,
    System::{Ioctl::*, Performance::*, IO::DeviceIoControl},
};

#[link(name = "kernel32")]
extern "system" {
    fn GetDevicePowerState(h: HANDLE, on: *mut i32) -> i32;
}

const COUNTERS: [&str; 8] = [
    "Disk Read Bytes/sec",
    "Disk Write Bytes/sec",
    "Disk Reads/sec",
    "Disk Writes/sec",
    "Avg. Disk Read Queue Length",
    "Avg. Disk Write Queue Length",
    "% Idle Time",
    "Current Disk Queue Length",
];
struct Query(PDH_HQUERY, [PDH_HCOUNTER; 8]);
impl Drop for Query {
    fn drop(&mut self) {
        unsafe {
            PdhCloseQuery(self.0);
        }
    }
}
fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}
type Values = [Option<PDH_RAW_COUNTER>; 8];
impl Query {
    fn new() -> Option<Self> {
        let mut h = null_mut();
        if unsafe { PdhOpenQueryW(null(), 0, &mut h) } != 0 {
            return None;
        }
        let mut q = Query(h, [null_mut(); 8]);
        for (counter, n) in q.1.iter_mut().zip(COUNTERS) {
            let path = wide(&format!(r"\PhysicalDisk(*)\{n}"));
            if unsafe { PdhAddEnglishCounterW(h, path.as_ptr(), 0, counter) } != 0 {
                *counter = null_mut()
            }
        }
        Some(q)
    }
    fn read(&self, rows: &mut BTreeMap<u32, Values>) -> bool {
        if unsafe { PdhCollectQueryData(self.0) } != 0 {
            return false;
        }
        for (i, &h) in self.1.iter().enumerate() {
            let (mut n, mut count) = (0, 0);
            if h.is_null()
                || unsafe { PdhGetRawCounterArrayW(h, &mut n, &mut count, null_mut()) }
                    != PDH_MORE_DATA
                || n == 0
                || n > 4 << 20
            {
                continue;
            }
            let mut buf = vec![0u64; (n as usize).div_ceil(8)];
            let ptr = buf.as_mut_ptr().cast::<PDH_RAW_COUNTER_ITEM_W>();
            if unsafe { PdhGetRawCounterArrayW(h, &mut n, &mut count, ptr) } != 0
                || count as usize > buf.len() * 8 / size_of::<PDH_RAW_COUNTER_ITEM_W>()
            {
                continue;
            }
            // PDH writes the instance names in the remainder of the same buffer.
            for item in unsafe { std::slice::from_raw_parts(ptr, count as usize) } {
                let p = item.szName as usize;
                let start = buf.as_ptr() as usize;
                if item.RawValue.CStatus > 1
                    || p < start
                    || p >= start + buf.len() * 8
                    || !item.szName.is_aligned()
                {
                    continue;
                }
                let name = unsafe {
                    std::slice::from_raw_parts(item.szName, (start + buf.len() * 8 - p) / 2)
                };
                let num = name
                    .split(|c| *c == 32 || *c == 0)
                    .next()
                    .unwrap_or_default();
                if let Ok(id) = String::from_utf16_lossy(num).parse::<u32>() {
                    rows.entry(id).or_default()[i] = Some(item.RawValue)
                }
            }
        }
        true
    }
}

thread_local! {static QUERY:RefCell<Option<Query>>=const{RefCell::new(None)};}
fn counters(v: Values) -> DISK_PERFORMANCE {
    let val = |i: usize| {
        v[i].map(|raw| raw.FirstValue)
            .filter(|x| *x >= 0)
            .unwrap_or(-1)
    };
    let count = |i| u32::try_from(val(i)).unwrap_or(u32::MAX);
    // Queue length is a PERF_COUNTER_100NS_QUEUELEN_TYPE. Its numerator
    // integrates outstanding requests, the same units as cumulative service time.
    DISK_PERFORMANCE {
        BytesRead: val(0),
        BytesWritten: val(1),
        ReadCount: count(2),
        WriteCount: count(3),
        ReadTime: val(4),
        WriteTime: val(5),
        IdleTime: val(6),
        QueueDepth: count(7),
        QueryTime: v[6]
            .or(v[4])
            .or(v[5])
            .map(|r| r.SecondValue)
            .filter(|x| *x > 0)
            .or_else(|| {
                v[0].map(|r| {
                    ((r.TimeStamp.dwHighDateTime as i64) << 32) + r.TimeStamp.dwLowDateTime as i64
                })
            })
            .unwrap_or(0),
        ..Default::default()
    }
}

fn performance(row: &mut V, new: &DISK_PERFORMANCE, old: Option<&DISK_PERFORMANCE>) {
    if new.BytesRead >= 0 {
        row["read"] = json!(new.BytesRead)
    }
    if new.BytesWritten >= 0 {
        row["write"] = json!(new.BytesWritten)
    }
    if new.QueueDepth != u32::MAX {
        row["inflight"] = json!(new.QueueDepth)
    }
    let Some(old) = old.filter(|o| o.QueryTime > 0 && o.QueryTime < new.QueryTime) else {
        return;
    };
    let t = (new.QueryTime - old.QueryTime) as f64 / 1e7;
    let delta = |a: i64, b: i64| (a >= 0 && b >= a).then(|| (b - a) as f64);
    for (key, a, b) in [
        ("read_rate", old.BytesRead, new.BytesRead),
        ("write_rate", old.BytesWritten, new.BytesWritten),
    ] {
        if let Some(bytes) = delta(a, b) {
            row[key] = json!(bytes / t)
        }
    }
    if let Some(idle) = delta(old.IdleTime, new.IdleTime) {
        row["busy"] = json!((100. - idle / 1e5 / t).clamp(0., 100.))
    }
    let times = (
        delta(old.ReadTime, new.ReadTime),
        delta(old.WriteTime, new.WriteTime),
    );
    if let (Some(read), Some(write)) = times {
        row["queue"] = json!((read + write) / 1e7 / t);
    }
    if [old.ReadCount, new.ReadCount, old.WriteCount, new.WriteCount].contains(&u32::MAX) {
        return;
    }
    let (Some(r), Some(w)) = (
        new.ReadCount.checked_sub(old.ReadCount),
        new.WriteCount.checked_sub(old.WriteCount),
    ) else {
        return;
    };
    let (r, w) = (r as f64, w as f64);
    row["reads"] = json!(r / t);
    row["writes"] = json!(w / t);
    row["iops"] = json!((r + w) / t);
    let (Some(read), Some(write)) = times else {
        return;
    };
    if r > 0. {
        row["read_ms"] = json!(read / 1e4 / r)
    }
    if w > 0. {
        row["write_ms"] = json!(write / 1e4 / w)
    }
    if r + w > 0. {
        row["latency"] = json!((read + write) / 1e4 / (r + w))
    }
}

fn number<const N: usize>(buf: &[u8], offset: usize) -> Option<[u8; N]> {
    buf.get(offset..offset + N)?.try_into().ok()
}
fn product(buf: &[u8]) -> Option<&str> {
    let pos = u32::from_le_bytes(number(
        buf,
        offset_of!(STORAGE_DEVICE_DESCRIPTOR, ProductIdOffset),
    )?) as usize;
    if pos < offset_of!(STORAGE_DEVICE_DESCRIPTOR, RawDeviceProperties) {
        return None;
    }
    let rest = buf.get(pos..)?;
    let s = std::str::from_utf8(&rest[..rest.iter().position(|b| *b == 0)?])
        .ok()?
        .trim();
    (!s.is_empty() && !s.chars().any(char::is_control)).then_some(s)
}

fn temperatures(buf: &[u8], id: u32, temps: &mut Vec<V>) {
    type D = STORAGE_TEMPERATURE_DATA_DESCRIPTOR;
    type I = STORAGE_TEMPERATURE_INFO;
    let Some(n) = number(buf, offset_of!(D, InfoCount)).map(u16::from_le_bytes) else {
        return;
    };
    for i in 0..n as usize {
        let off = offset_of!(D, TemperatureInfo) + i * size_of::<I>();
        let Some(raw) = buf.get(off..off + size_of::<I>()) else {
            break;
        };
        let index = u16::from_le_bytes(number(raw, offset_of!(I, Index)).unwrap());
        let temp = i16::from_le_bytes(number(raw, offset_of!(I, Temperature)).unwrap());
        if !(-50..=150).contains(&temp) || temp == 0 {
            continue;
        }
        temps.push(json!({
            "kind":"drive", "disk":format!("Disk {id}"), "index":index,
            "name":format!("Disk {id} sensor {index}"), "source":"Windows storage",
            "id":format!("disk:{id}:{index}"), "celsius":temp
        }));
    }
}

struct Device(HANDLE);
impl Drop for Device {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}
impl Device {
    fn query<'a>(&self, prop: Option<STORAGE_PROPERTY_ID>, buf: &'a mut [u8]) -> Option<&'a [u8]> {
        self.request(prop, PropertyStandardQuery, buf)
    }

    fn request<'a>(
        &self,
        prop: Option<STORAGE_PROPERTY_ID>,
        kind: STORAGE_QUERY_TYPE,
        buf: &'a mut [u8],
    ) -> Option<&'a [u8]> {
        let mut on = 0;
        if unsafe { GetDevicePowerState(self.0, &mut on) } == 0 || on == 0 {
            return None;
        }
        let query = STORAGE_PROPERTY_QUERY {
            PropertyId: prop.unwrap_or_default(),
            QueryType: kind,
            ..Default::default()
        };
        let (code, inp, size) = if prop.is_some() {
            (
                IOCTL_STORAGE_QUERY_PROPERTY,
                (&query as *const STORAGE_PROPERTY_QUERY).cast(),
                size_of::<STORAGE_PROPERTY_QUERY>() as u32,
            )
        } else {
            (IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, null(), 0)
        };
        let mut n = 0;
        if unsafe {
            DeviceIoControl(
                self.0,
                code,
                inp,
                size,
                buf.as_mut_ptr().cast(),
                buf.len() as u32,
                &mut n,
                null_mut(),
            )
        } == 0
        {
            return None;
        }
        buf.get(..n as usize)
    }
}

// A device number is local to this boot. Keep the display fields only for
// continuously present disks whose counters have not reset. Avoid polling
// storage hardware at graph-refresh frequency.
#[derive(Default)]
struct Metadata {
    fields: V,
    sensors: Vec<V>,
    checked: Option<Instant>,
    temperature_unsupported: bool,
    active_sampled: bool,
}
thread_local! {
    static CACHE: RefCell<HashMap<u32, Metadata>> = RefCell::new(HashMap::new());
}

#[allow(non_upper_case_globals)]
fn refresh(id: u32, cache: &mut Metadata, active: bool) {
    let path = wide(&format!(r"\\.\PhysicalDrive{id}"));
    let h = unsafe {
        CreateFileW(
            path.as_ptr(),
            0,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            null(),
            OPEN_EXISTING,
            0,
            null_mut(),
        )
    };
    if h == INVALID_HANDLE_VALUE {
        return;
    }
    let device = Device(h);
    let row = &mut cache.fields;
    let mut buf = [0u8; 4096];
    if let Some(desc) = device.query(Some(StorageDeviceProperty), &mut buf) {
        if let Some(model) = product(desc) {
            row["model"] = json!(model)
        }
        if let Some(bus) =
            number(desc, offset_of!(STORAGE_DEVICE_DESCRIPTOR, BusType)).map(i32::from_le_bytes)
        {
            row["type"] = json!(match bus {
                BusTypeNvme => "NVMe",
                BusTypeSata => "SATA",
                BusTypeUsb => "USB",
                BusTypeSas => "SAS",
                BusTypeScsi => "SCSI",
                BusTypeRAID => "RAID",
                BusTypeVirtual => "Virtual",
                BusTypeSd => "SD",
                BusTypeSpaces => "Storage Spaces",
                _ => "Disk",
            });
        }
    }
    if let Some(size) = device
        .query(None, &mut buf)
        .and_then(|b| number(b, offset_of!(DISK_GEOMETRY_EX, DiskSize)))
        .map(i64::from_le_bytes)
        .filter(|v| *v > 0)
    {
        row["capacity"] = json!(size)
    }
    if !active || cache.temperature_unsupported {
        return;
    }
    let heat = Some(StorageDeviceTemperatureProperty);
    if device
        .request(heat, PropertyExistsQuery, &mut buf)
        .is_none()
    {
        cache.temperature_unsupported = true;
        return;
    }
    if let Some(desc) = device.query(heat, &mut buf) {
        temperatures(desc, id, &mut cache.sensors);
    } else {
        cache.temperature_unsupported = true;
    }
}

fn metadata(id: u32, cache: &mut Metadata, row: &mut V, temps: &mut Vec<V>) {
    let active = ["read_rate", "write_rate", "iops"]
        .iter()
        .any(|k| row[*k].as_f64().is_some_and(|v| v > 0.));
    let due = cache
        .checked
        .is_none_or(|t| t.elapsed() >= Duration::from_secs(10));
    // Read the model and size on discovery. Ask for thermal readings
    // only after actual I/O, with a 10-second freshness limit. An idle
    // disk does not get prodded just to keep a temperature on screen.
    if due || (active && !cache.active_sampled) {
        cache.sensors.clear();
        let incomplete = cache.fields["model"].is_null() || cache.fields["capacity"].is_null();
        if (cache.fields.is_null() && cache.checked.is_none())
            || (active && (incomplete || !cache.temperature_unsupported))
        {
            refresh(id, cache, active);
            cache.active_sampled |= active;
            cache.checked = Some(Instant::now());
        }
    }
    if let Some(fields) = cache.fields.as_object() {
        for (key, value) in fields {
            row[key] = value.clone();
        }
    }
    for sensor in &cache.sensors {
        let mut reading = sensor.clone();
        reading["age"] = json!(cache.checked.map(|t| t.elapsed().as_secs()));
        if reading["index"] == 0 {
            row["temp"] = reading["celsius"].clone();
        }
        temps.push(reading);
    }
}

pub fn disks(prev: &mut HashMap<u32, DISK_PERFORMANCE>, temps: &mut Vec<V>) -> Vec<V> {
    let mut data = BTreeMap::new();
    QUERY.with_borrow_mut(|slot| {
        if slot.is_none() {
            *slot = Query::new()
        }
        if let Some(q) = slot {
            if !q.read(&mut data) {
                *slot = None
            }
        }
    });
    let mut buf = vec![0u16; 32768];
    let size = unsafe { QueryDosDeviceW(null(), buf.as_mut_ptr(), buf.len() as u32) };
    let prefix = wide("PhysicalDrive");
    for item in buf[..size as usize].split(|x| *x == 0) {
        if let Some(id) = item
            .strip_prefix(&prefix[..prefix.len() - 1])
            .and_then(|s| String::from_utf16_lossy(s).parse::<u32>().ok())
        {
            data.entry(id).or_default();
        }
    }
    let previous = std::mem::take(prev);
    CACHE.with_borrow_mut(|cache| {
        cache.retain(|id, _| data.contains_key(id));
        data.into_iter()
            .map(|(id, values)| {
                let mut row = json!({"name":format!("Disk {id}"),"type":"Disk"});
                let new = counters(values);
                let old = previous.get(&id).filter(|old| {
                    (new.BytesRead < 0 || new.BytesRead >= old.BytesRead)
                        && (new.BytesWritten < 0 || new.BytesWritten >= old.BytesWritten)
                        && (new.IdleTime < 0 || new.IdleTime >= old.IdleTime)
                });
                if old.is_none() {
                    cache.remove(&id);
                }
                performance(&mut row, &new, old);
                prev.insert(id, new);
                metadata(id, cache.entry(id).or_default(), &mut row, temps);
                row
            })
            .collect()
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn live_disks() {
        let mut p = HashMap::new();
        let mut t = vec![];
        disks(&mut p, &mut t);
        std::thread::sleep(std::time::Duration::from_millis(1100));
        t.clear();
        let d = disks(&mut p, &mut t);
        println!("disks={} sensors={}", d.len(), t.len());
        for k in [
            "capacity",
            "type",
            "model",
            "busy",
            "read_rate",
            "queue",
            "iops",
            "temp",
        ] {
            println!("{}: {}", k, d.iter().filter(|r| !r[k].is_null()).count())
        }
        assert!(d
            .iter()
            .all(|r| r["busy"].as_f64().is_none_or(|b| (0.0..=100.).contains(&b))));
    }
    #[test]
    fn rates() {
        let mut r = json!({});
        let old = DISK_PERFORMANCE {
            QueryTime: 123,
            ..Default::default()
        };
        let new = DISK_PERFORMANCE {
            QueryTime: 10000123,
            IdleTime: 3000000,
            ReadTime: 4000000,
            WriteTime: 6000000,
            ReadCount: 100,
            WriteCount: 100,
            BytesRead: 200,
            ..Default::default()
        };
        performance(&mut r, &new, Some(&old));
        assert_eq!(r["busy"], 70.);
        assert_eq!(r["latency"], 5.);
        assert_eq!(r["queue"], 1.);
        assert_eq!(r["read_rate"], 200.);
    }
    #[test]
    fn ignores_invalid_and_partial_temperature_records() {
        type D = STORAGE_TEMPERATURE_DATA_DESCRIPTOR;
        let off = offset_of!(D, TemperatureInfo);
        let stride = size_of::<STORAGE_TEMPERATURE_INFO>();
        let mut b = vec![0u8; off + 2 * stride];
        let n = offset_of!(D, InfoCount);
        b[n..n + 2].copy_from_slice(&3u16.to_le_bytes());
        b[off + 2..off + 4].copy_from_slice(&39i16.to_le_bytes());
        b[off + stride + 2..off + stride + 4].copy_from_slice(&i16::MIN.to_le_bytes());
        let mut sensors = vec![];
        temperatures(&b, 3, &mut sensors);
        assert_eq!(sensors.len(), 1);
        assert_eq!(sensors[0]["celsius"], 39);
        assert_eq!(sensors[0]["disk"], "Disk 3");
    }

    #[test]
    fn absent_counters_do_not_turn_into_zeroes() {
        let mut r = json!({});
        let p = counters([None; 8]);
        performance(&mut r, &p, None);
        assert_eq!(r, json!({}));
    }
    #[test]
    fn truncated() {
        let mut b = [0u8; 64];
        b[16..20].copy_from_slice(&42u32.to_le_bytes());
        b[42..45].copy_from_slice(b"ssd");
        assert_eq!(product(&b), Some("ssd"));
        assert_eq!(product(&b[..45]), None);
    }
}
