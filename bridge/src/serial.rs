//! The calculator's USB serial port.

use std::io::{self, Read, Write};
use std::time::Duration;

// USB IDs a calculator running SAXCE shows up as: the generic CDC-ACM ID and TI's own.
const CALC_USB_IDS: [(u16, u16); 2] = [(0x16C0, 0x05E1), (0x0451, 0xE008)];

pub trait Port: Send {
    /// Whatever has arrived, without waiting; 0 if nothing.
    fn poll_read(&mut self, buf: &mut [u8]) -> io::Result<usize>;
    fn send(&mut self, data: &[u8]) -> io::Result<()>;
}

struct UsbPort(Box<dyn serialport::SerialPort>);

impl Port for UsbPort {
    fn poll_read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let waiting = self.0.bytes_to_read()? as usize; // fails once unplugged
        if waiting == 0 {
            return Ok(0);
        }
        let n = waiting.min(buf.len());
        self.0.read(&mut buf[..n])
    }

    fn send(&mut self, data: &[u8]) -> io::Result<()> {
        self.0.write_all(data)
    }
}

pub fn open(device: &str) -> io::Result<Box<dyn Port>> {
    let mut port = serialport::new(device, 115_200).timeout(Duration::from_secs(1)).open()?;
    let _ = port.write_data_terminal_ready(true);
    Ok(Box::new(UsbPort(port)))
}

/// (device, description, looks like a calculator), calculators first.
pub fn list(extra: &serde_json::Value) -> Vec<(String, String, bool)> {
    let mut ids = CALC_USB_IDS.to_vec();
    for pair in extra.as_array().into_iter().flatten() {
        if let (Some(v), Some(p)) = (pair[0].as_u64(), pair[1].as_u64()) {
            ids.push((v as u16, p as u16));
        }
    }
    let mut out: Vec<_> = serialport::available_ports()
        .unwrap_or_default()
        .into_iter()
        .map(|p| match p.port_type {
            serialport::SerialPortType::UsbPort(u) => {
                let desc = u.product.unwrap_or_else(|| p.port_name.clone());
                (p.port_name, desc, ids.contains(&(u.vid, u.pid)))
            }
            _ => (p.port_name.clone(), p.port_name, false),
        })
        .collect();
    out.sort_by(|a, b| (!a.2, &a.0).cmp(&(!b.2, &b.0)));
    out
}
