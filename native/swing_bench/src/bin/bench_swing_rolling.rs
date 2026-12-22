use std::time::Instant;
use swing_bench::*;

fn main() {
    let (model, _) = load_input("bench_swing_rolling", true);
    let mut yuv = vec![0; YUV_BYTES];
    let mut rgb = vec![0; RGB_BYTES];
    let mut rolling = RollingFeatures::default();
    let mut prep = Vec::with_capacity(500);
    let mut classify = Vec::with_capacity(500);
    let mut total = Vec::with_capacity(500);
    let mut last = 0.0;
    let mut checksum = 0u64;
    for rep in 0..512 {
        fill_yuv(&mut yuv, rep * 11, false);
        let start = Instant::now();
        resize_convert(&yuv, &mut rgb);
        rolling.push_rgb(&rgb);
        let scoring = Instant::now();
        if let Some(value) = rolling.classify(&model) {
            last = value;
            checksum += (value.abs() * 1000.0) as u64;
        }
        let end = Instant::now();
        if rep >= 12 {
            prep.push((scoring - start).as_secs_f64() * 1000.0);
            classify.push((end - scoring).as_secs_f64() * 1000.0);
            total.push((end - start).as_secs_f64() * 1000.0);
        }
    }

    let mut window = vec![0; FRAMES * RGB_BYTES];
    for (t, frame) in window.chunks_exact_mut(RGB_BYTES).enumerate() {
        fill_yuv(&mut yuv, (512 - FRAMES + t) * 11, false);
        resize_convert(&yuv, frame);
    }
    let mut features = [0.0; FEATURES];
    full_features(&window, &mut features);
    let reference = logit(&features, &model);
    let error = (reference - last).abs();
    for (label, times) in [
        ("resize_pool", &mut prep),
        ("classify", &mut classify),
        ("total", &mut total),
    ] {
        let (p50, p95) = percentiles(times, false);
        println!("{label}_p50_ms={p50:.4}\n{label}_p95_ms={p95:.4}");
    }
    println!("reference_logit={reference:.7} rolling_logit={last:.7} max_abs_error={error:.9} checksum={checksum}");
    if !error.is_finite() || error >= 1e-4 {
        std::process::exit(1);
    }
}
