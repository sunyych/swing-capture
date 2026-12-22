use std::{hint::black_box, time::Instant};
use swing_bench::*;

fn main() {
    let (model, raw) = load_input("bench_swing_gpu", true);
    let mut samples = Vec::with_capacity(100);
    let mut features = [0.0; FEATURES];
    let mut cpu = 0.0;
    for rep in 0..110 {
        let start = Instant::now();
        full_features(black_box(&raw), &mut features);
        cpu = black_box(logit(&features, &model));
        if rep >= 10 {
            samples.push(ms(start));
        }
    }
    let (p50, p95) = percentiles(&mut samples, true);
    println!("CPU logit: {cpu:.10}\nCPU p50/p95 ms: {p50:.5} / {p95:.5}");
    #[cfg(target_os = "android")]
    if let Err(error) = gpu_run(&model, &raw, &features, cpu) {
        eprintln!("{error}");
        std::process::exit(1);
    }
    #[cfg(not(target_os = "android"))]
    println!("GLES benchmark requires Android");
}

#[cfg(target_os = "android")]
fn gpu_run(model: &Model, raw: &[u8], features: &[f32; FEATURES], cpu: f64) -> Result<(), String> {
    use gles::*;
    let packed = pack(raw);
    let mut gpu = Compute::<4>::new(include_str!("../gpu.comp"))?;
    gpu.upload_words(0, &packed, STREAM_DRAW)?;
    gpu.upload_weights(1, model)?;
    gpu.reserve(2, FEATURES, DYNAMIC_READ)?;
    gpu.reserve(3, 1, DYNAMIC_READ)?;
    let run = |gpu: &Compute<4>| {
        gpu.dispatch(0, FEATURES, false);
        gpu.dispatch(1, 1, true);
        gpu.logit(3)
    };
    let score = run(&gpu)?;
    let mut words = vec![0; FEATURES];
    gpu.read_words(2, &mut words)?;
    let diff = words
        .iter()
        .zip(features)
        .map(|(&word, &cpu)| (f32::from_bits(word) - cpu).abs())
        .try_fold(0.0f32, |max, diff| {
            diff.is_finite().then_some(max.max(diff))
        })
        .ok_or("GPU features are non-finite")?;
    let mut samples = Vec::with_capacity(100);
    for rep in 0..110 {
        let start = Instant::now();
        gpu.upload_words(0, &packed, STREAM_DRAW)?;
        run(&gpu)?;
        if rep >= 10 {
            samples.push(ms(start));
        }
    }
    let (p50, p95) = percentiles(&mut samples, true);
    println!(
        "GL renderer: {}\nGPU logit: {score:.10} abs diff: {:.10} max_feature_diff={diff:.9}",
        gpu.renderer()?,
        (cpu - score).abs()
    );
    println!(
        "GPU upload+compute+sync+readback p50/p95 ms: {p50:.5} / {p95:.5} reps: {}",
        samples.len()
    );
    if diff > 1e-6 {
        return Err("CPU and GPU features differ beyond tolerance".into());
    }
    check_logit(cpu, score, 1e-4)
}
