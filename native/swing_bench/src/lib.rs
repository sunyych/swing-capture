use std::{env, fs, time::Instant};

#[cfg(target_os = "android")]
pub mod gles;

pub const FRAMES: usize = 12;
pub const SIZE: usize = 96;
const GRID: usize = 16;
const CELL: usize = SIZE / GRID;
pub const POOLS: usize = GRID * GRID * 3;
pub const FEATURES: usize = (FRAMES * 2 - 1) * POOLS;
pub const RGB_BYTES: usize = SIZE * SIZE * 3;
const SW: usize = 1280;
const SH: usize = 720;
const Y_BYTES: usize = SW * SH;
pub const YUV_BYTES: usize = Y_BYTES * 3 / 2;
const NORM: f32 = (CELL * CELL * 255) as f32;

pub type Model = [f32; FEATURES + 1];
pub type Pool = [u16; POOLS];
type Features = [f32; FEATURES];

pub fn load_input(name: &str, needs_rgb: bool) -> (Box<Model>, Vec<u8>) {
    let args: Vec<_> = env::args_os().collect();
    if args.len() != 2 {
        eprintln!("usage: {name} <bench-input.bin>");
        std::process::exit(2);
    }
    let read = || -> Result<_, String> {
        let mut bytes = fs::read(&args[1]).map_err(|error| error.to_string())?;
        let weights_end = (FEATURES + 1) * 4;
        if bytes.len() < weights_end
            || (needs_rgb && bytes.len() < weights_end + FRAMES * RGB_BYTES)
        {
            return Err("truncated benchmark input".into());
        }
        let weights: Vec<f32> = bytes[..weights_end]
            .chunks_exact(4)
            .map(|chunk| f32::from_le_bytes(chunk.try_into().unwrap()))
            .collect();
        if !weights.iter().all(|value| value.is_finite()) {
            return Err("non-finite benchmark weights".into());
        }
        if needs_rgb {
            bytes.truncate(weights_end + FRAMES * RGB_BYTES);
        } else {
            bytes.truncate(weights_end);
        }
        Ok((
            weights.into_boxed_slice().try_into().unwrap(),
            bytes.split_off(weights_end),
        ))
    };
    read().unwrap_or_else(|error| {
        eprintln!("{name}: {error}");
        std::process::exit(2);
    })
}

pub fn fill_yuv(yuv: &mut [u8], shift: usize, vary_planes: bool) {
    for (i, byte) in yuv.iter_mut().enumerate() {
        let plane_shift = if vary_planes { (i / Y_BYTES) * 19 } else { 0 };
        *byte = (i * 37 + i / 97 + shift + plane_shift) as u8;
    }
}

pub fn resize_convert(src: &[u8], dst: &mut [u8]) {
    assert_eq!(src.len(), YUV_BYTES);
    assert_eq!(dst.len(), RGB_BYTES);
    const SCALE: f32 = SIZE as f32 / SW as f32;
    const OFFSET_Y: f32 = (SIZE as f32 - SH as f32 * SCALE) * 0.5;
    let clamp = |value: f32| (value.clamp(0.0, 255.0) + 0.5) as u8;
    dst.fill(0);
    for dy in 0..SIZE {
        let sy = (dy as f32 + 0.5 - OFFSET_Y) / SCALE - 0.5;
        if !(0.0..=(SH - 1) as f32).contains(&sy) {
            continue;
        }
        let y0 = sy as usize;
        let y1 = (y0 + 1).min(SH - 1);
        let fy = sy - y0 as f32;
        for dx in 0..SIZE {
            let sx = (dx as f32 + 0.5) / SCALE - 0.5;
            let x0 = sx as usize;
            let x1 = (x0 + 1).min(SW - 1);
            let fx = sx - x0 as f32;
            let yy = (1.0 - fx) * (1.0 - fy) * f32::from(src[y0 * SW + x0])
                + fx * (1.0 - fy) * f32::from(src[y0 * SW + x1])
                + (1.0 - fx) * fy * f32::from(src[y1 * SW + x0])
                + fx * fy * f32::from(src[y1 * SW + x1]);
            let chroma = y0 / 2 * (SW / 2) + x0 / 2;
            let u = f32::from(src[Y_BYTES + chroma]) - 128.0;
            let v = f32::from(src[Y_BYTES + Y_BYTES / 4 + chroma]) - 128.0;
            let luma = (yy - 16.0).max(0.0) * 1.164383;
            let p = (dy * SIZE + dx) * 3;
            dst[p] = clamp(luma + 1.596027 * v);
            dst[p + 1] = clamp(luma - 0.391762 * u - 0.812968 * v);
            dst[p + 2] = clamp(luma + 2.017232 * u);
        }
    }
}

pub fn pool_rgb(rgb: &[u8]) -> Pool {
    assert_eq!(rgb.len(), RGB_BYTES);
    let mut pool = [0; POOLS];
    for (row, pixels) in rgb.chunks_exact(SIZE * 3).enumerate() {
        for (col, pixel) in pixels.chunks_exact(3).enumerate() {
            let base = (row / CELL * GRID + col / CELL) * 3;
            for channel in 0..3 {
                pool[base + channel] += u16::from(pixel[channel]);
            }
        }
    }
    pool
}

fn normalize(sum: u16) -> f32 {
    f32::from(sum) / NORM
}

pub fn full_features(rgb: &[u8], features: &mut Features) {
    assert_eq!(rgb.len(), FRAMES * RGB_BYTES);
    let (means, changes) = features.split_at_mut(FRAMES * POOLS);
    let mut previous = [0; POOLS];
    for (t, frame) in rgb.chunks_exact(RGB_BYTES).enumerate() {
        let pool = pool_rgb(frame);
        for k in 0..POOLS {
            means[t * POOLS + k] = normalize(pool[k]);
            if t > 0 {
                changes[(t - 1) * POOLS + k] = normalize(pool[k].abs_diff(previous[k]));
            }
        }
        previous = pool;
    }
}

pub fn logit(features: &Features, weights: &Model) -> f64 {
    weighted_sum(f64::from(weights[FEATURES]), features, weights)
}

fn weighted_sum(initial: f64, values: &[f32], weights: &[f32]) -> f64 {
    values
        .iter()
        .zip(weights)
        .fold(initial, |sum, (&value, &weight)| {
            sum + f64::from(value) * f64::from(weight)
        })
}

/// Caches normalized means and incoming temporal differences per frame.
#[derive(Default)]
pub struct RollingFeatures {
    slots: [FeatureSlot; FRAMES],
    next: usize,
    len: usize,
}

struct FeatureSlot {
    pool: Pool,
    mean: [f32; POOLS],
    incoming: [f32; POOLS],
}

impl Default for FeatureSlot {
    fn default() -> Self {
        Self {
            pool: [0; POOLS],
            mean: [0.0; POOLS],
            incoming: [0.0; POOLS],
        }
    }
}

impl RollingFeatures {
    pub fn push_rgb(&mut self, rgb: &[u8]) {
        let pool = pool_rgb(rgb);
        let previous = &self.slots[(self.next + FRAMES - 1) % FRAMES].pool;
        let incoming = std::array::from_fn(|k| normalize(pool[k].abs_diff(previous[k])));
        self.slots[self.next] = FeatureSlot {
            pool,
            mean: pool.map(normalize),
            incoming,
        };
        self.next = (self.next + 1) % FRAMES;
        self.len = (self.len + 1).min(FRAMES);
    }

    pub fn classify(&self, model: &Model) -> Option<f64> {
        if self.len < FRAMES {
            return None;
        }
        let mut score = f64::from(model[FEATURES]);
        for t in 0..FRAMES {
            let slot = &self.slots[(self.next + t) % FRAMES];
            score = weighted_sum(score, &slot.mean, &model[t * POOLS..]);
        }
        for t in 1..FRAMES {
            let slot = &self.slots[(self.next + t) % FRAMES];
            score = weighted_sum(score, &slot.incoming, &model[(FRAMES + t - 1) * POOLS..]);
        }
        Some(score)
    }
}

pub fn ms(start: Instant) -> f64 {
    start.elapsed().as_secs_f64() * 1000.0
}

pub fn percentiles(samples: &mut [f64], legacy_floor: bool) -> (f64, f64) {
    samples.sort_unstable_by(f64::total_cmp);
    let n = samples.len();
    if legacy_floor {
        return (
            samples[(n - 1) / 2],
            samples[((n - 1) as f64 * 0.95) as usize],
        );
    }
    (
        (samples[(n - 1) / 2] + samples[n / 2]) * 0.5,
        samples[(n * 95).div_ceil(100) - 1],
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn temporal_feature_is_absolute_difference_of_signed_cell_sums() {
        let mut frames = vec![0; FRAMES * RGB_BYTES];
        frames[0] = 255;
        frames[RGB_BYTES + 3] = 255;
        frames[2 * RGB_BYTES] = 255;
        frames[2 * RGB_BYTES + 3] = 255;
        let mut features = [0.0; FEATURES];
        full_features(&frames, &mut features);
        assert_eq!(features[0], 1.0 / 36.0);
        assert_eq!(features[FRAMES * POOLS], 0.0);
        assert_eq!(features[(FRAMES + 1) * POOLS], 1.0 / 36.0);
    }

    #[test]
    fn rolling_matches_full_extraction_before_and_after_wrap() {
        let mut rolling = RollingFeatures::default();
        let mut window = vec![0; FRAMES * RGB_BYTES];
        let model = std::array::from_fn(|i| ((i * 13 % 41) as f32 - 20.0) / 31.0);
        let mut features = [0.0; FEATURES];
        for i in 0..(3 * FRAMES + 5) {
            window.copy_within(RGB_BYTES.., 0);
            let newest = &mut window[(FRAMES - 1) * RGB_BYTES..];
            for (p, value) in newest.iter_mut().enumerate() {
                *value = (p * (i + 1) + p / 7 + i * 17) as u8;
            }
            rolling.push_rgb(newest);
            if i + 1 < FRAMES {
                assert_eq!(rolling.classify(&model), None);
            } else {
                full_features(&window, &mut features);
                assert_eq!(rolling.classify(&model), Some(logit(&features, &model)));
            }
        }
    }
}
