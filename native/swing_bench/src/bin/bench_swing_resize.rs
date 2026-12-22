use std::{hint::black_box, time::Instant};
use swing_bench::*;

fn main() {
    let mut yuv = vec![0; YUV_BYTES];
    let mut rgb = vec![0; RGB_BYTES];
    fill_yuv(&mut yuv, 0, false);
    let mut times = Vec::with_capacity(500);
    let mut checksum = 0u64;
    for i in 0..500 {
        let start = Instant::now();
        resize_convert(black_box(&yuv), black_box(&mut rgb));
        times.push(ms(start));
        checksum += u64::from(rgb[(i * 97) % rgb.len()]);
    }
    let (median, p95) = percentiles(&mut times, false);
    println!("input=1280x720 YUV420P output=96x96 RGB reps=500\nmedian_ms={median:.4}\np95_ms={p95:.4}\nchecksum={checksum}");
}
