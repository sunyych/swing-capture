use std::{hint::black_box, time::Instant};
use swing_bench::*;

fn print_times(label: &str, samples: &mut [f64]) {
    let (p50, p95) = percentiles(samples, true);
    println!("{label} p50/p95={p50:.5}/{p95:.5} ms");
}

fn main() {
    let (model, _) = load_input("bench_swing_pipeline", false);
    let mut yuv = vec![0; FRAMES * YUV_BYTES];
    let mut rgb = vec![0; FRAMES * RGB_BYTES];
    fill_yuv(&mut yuv, 0, true);
    let mut timings = Vec::with_capacity(100);
    let mut resize = Vec::with_capacity(100);
    let mut features = [0.0; FEATURES];
    let mut cpu = 0.0;
    for rep in 0..110 {
        let start = Instant::now();
        for (input, output) in black_box(&yuv)
            .chunks_exact(YUV_BYTES)
            .zip(rgb.chunks_exact_mut(RGB_BYTES))
        {
            resize_convert(input, output);
        }
        let elapsed = ms(start);
        full_features(&rgb, &mut features);
        cpu = black_box(logit(&features, &model));
        if rep >= 10 {
            timings.push(ms(start));
            resize.push(elapsed);
        }
    }
    println!("CPU={cpu:.10}");
    print_times("CPU pipeline", &mut timings);
    print_times("CPU resize-only", &mut resize);
    #[cfg(target_os = "android")]
    if let Err(error) = gpu_run(&model, &yuv, &rgb, cpu) {
        eprintln!("{error}");
        std::process::exit(1);
    }
    #[cfg(not(target_os = "android"))]
    println!("GLES benchmark requires Android");
}

#[cfg(target_os = "android")]
fn gpu_run(model: &Model, yuv: &[u8], rgb: &[u8], cpu: f64) -> Result<(), String> {
    use gles::*;
    let packed = pack(yuv);
    let pixels = FRAMES * SIZE * SIZE;
    let mut gpu = Compute::<5>::new(include_str!("../pipeline.comp"))?;
    gpu.upload_words(0, &packed, DYNAMIC_DRAW)?;
    gpu.reserve(1, pixels, DYNAMIC_DRAW)?;
    gpu.reserve(2, FEATURES, DYNAMIC_DRAW)?;
    gpu.upload_weights(3, model)?;
    gpu.reserve(4, 1, DYNAMIC_READ)?;
    let run = |gpu: &Compute<5>, read_rgb: bool| {
        gpu.dispatch(0, pixels, read_rgb);
        gpu.dispatch(1, FEATURES, false);
        gpu.dispatch(2, 1, true);
        gpu.logit(4)
    };
    let score = run(&gpu, true)?;
    let mut words = vec![0; pixels];
    gpu.read_words(1, &mut words)?;
    let max_rgb_byte_diff = words
        .iter()
        .zip(rgb.chunks_exact(3))
        .flat_map(|(word, cpu)| word.to_le_bytes().into_iter().zip(cpu))
        .map(|(gpu, &cpu)| gpu.abs_diff(cpu))
        .max()
        .unwrap();
    let mut resident = Vec::with_capacity(100);
    let mut upload = Vec::with_capacity(100);
    let mut convert = Vec::with_capacity(100);
    for rep in 0..110 {
        let start = Instant::now();
        gpu.dispatch(0, pixels, true);
        gpu.finish()?;
        let conversion = ms(start);
        let start = Instant::now();
        run(&gpu, false)?;
        let without_upload = ms(start);
        let start = Instant::now();
        gpu.upload_words(0, &packed, DYNAMIC_DRAW)?;
        run(&gpu, false)?;
        if rep >= 10 {
            upload.push(ms(start));
            resident.push(without_upload);
            convert.push(conversion);
        }
    }
    println!("renderer={} CPU={cpu:.10} GPU={score:.10} absdiff={:.10} max_rgb_byte_diff={max_rgb_byte_diff}", gpu.renderer()?, (cpu - score).abs());
    print_times("GPU resident", &mut resident);
    print_times("GPU YUV-to-RGB only", &mut convert);
    print_times("GPU full YUV upload", &mut upload);
    if max_rgb_byte_diff > 2 {
        return Err("CPU and GPU RGB values differ beyond tolerance".into());
    }
    check_logit(cpu, score, 1e-3)
}
