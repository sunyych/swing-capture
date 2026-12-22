use std::{
    ffi::{c_char, c_void, CStr},
    mem::size_of_val,
    ptr::{null, null_mut},
};

type Handle = *mut c_void;
const SSBO: u32 = 0x90d2;
pub const STREAM_DRAW: u32 = 0x88e0;
pub const STATIC_DRAW: u32 = 0x88e4;
pub const DYNAMIC_DRAW: u32 = 0x88e8;
pub const DYNAMIC_READ: u32 = 0x88e9;

#[link(name = "EGL")]
unsafe extern "C" {
    fn eglGetDisplay(native: Handle) -> Handle;
    fn eglInitialize(display: Handle, major: *mut i32, minor: *mut i32) -> u32;
    fn eglBindAPI(api: u32) -> u32;
    fn eglChooseConfig(
        display: Handle,
        attrs: *const i32,
        config: *mut Handle,
        size: i32,
        count: *mut i32,
    ) -> u32;
    fn eglCreatePbufferSurface(display: Handle, config: Handle, attrs: *const i32) -> Handle;
    fn eglCreateContext(
        display: Handle,
        config: Handle,
        shared: Handle,
        attrs: *const i32,
    ) -> Handle;
    fn eglMakeCurrent(display: Handle, draw: Handle, read: Handle, context: Handle) -> u32;
    fn eglDestroyContext(display: Handle, context: Handle) -> u32;
    fn eglDestroySurface(display: Handle, surface: Handle) -> u32;
    fn eglTerminate(display: Handle) -> u32;
    fn eglGetError() -> i32;
}

#[link(name = "GLESv3")]
unsafe extern "C" {
    fn glCreateShader(kind: u32) -> u32;
    fn glShaderSource(shader: u32, count: i32, source: *const *const c_char, length: *const i32);
    fn glCompileShader(shader: u32);
    fn glGetShaderiv(shader: u32, name: u32, value: *mut i32);
    fn glGetShaderInfoLog(shader: u32, capacity: i32, length: *mut i32, log: *mut c_char);
    fn glDeleteShader(shader: u32);
    fn glCreateProgram() -> u32;
    fn glAttachShader(program: u32, shader: u32);
    fn glLinkProgram(program: u32);
    fn glGetProgramiv(program: u32, name: u32, value: *mut i32);
    fn glGetProgramInfoLog(program: u32, capacity: i32, length: *mut i32, log: *mut c_char);
    fn glUseProgram(program: u32);
    fn glGetUniformLocation(program: u32, name: *const c_char) -> i32;
    fn glUniform1i(location: i32, value: i32);
    fn glGenBuffers(count: i32, buffers: *mut u32);
    fn glBindBuffer(target: u32, buffer: u32);
    fn glBindBufferBase(target: u32, slot: u32, buffer: u32);
    fn glBufferData(target: u32, size: isize, data: *const c_void, usage: u32);
    fn glDispatchCompute(x: u32, y: u32, z: u32);
    fn glMemoryBarrier(bits: u32);
    fn glFinish();
    fn glMapBufferRange(target: u32, offset: isize, length: isize, access: u32) -> *mut c_void;
    fn glUnmapBuffer(target: u32) -> u8;
    fn glGetString(name: u32) -> *const c_char;
    fn glGetError() -> u32;
}

pub struct Compute<const N: usize> {
    display: Handle,
    surface: Handle,
    context: Handle,
    mode: i32,
    buffers: [u32; N],
    sizes: [usize; N],
}

fn egl_error(operation: &str) -> String {
    format!("{operation} failed with EGL error {:#x}", unsafe {
        eglGetError()
    })
}

fn check_gl(operation: &str) -> Result<(), String> {
    let error = unsafe { glGetError() };
    if error == 0 {
        Ok(())
    } else {
        Err(format!("{operation} failed with GL error {error:#x}"))
    }
}

impl<const N: usize> Compute<N> {
    pub fn new(source: &str) -> Result<Self, String> {
        // The benchmark owns one GLES context and uses it only on this thread.
        unsafe {
            let display = eglGetDisplay(null_mut());
            if display.is_null() || eglInitialize(display, null_mut(), null_mut()) == 0 {
                return Err(egl_error("eglInitialize"));
            }
            let mut gpu = Self {
                display,
                surface: null_mut(),
                context: null_mut(),
                mode: -1,
                buffers: [0; N],
                sizes: [0; N],
            };
            if eglBindAPI(0x30a0) == 0 {
                return Err(egl_error("eglBindAPI"));
            }
            let mut config = null_mut();
            let mut count = 0;
            let attrs = [0x3040, 0x40, 0x3033, 1, 0x3038];
            if eglChooseConfig(display, attrs.as_ptr(), &mut config, 1, &mut count) == 0
                || count == 0
            {
                return Err(egl_error("eglChooseConfig"));
            }
            let surface_attrs = [0x3057, 1, 0x3056, 1, 0x3038];
            gpu.surface = eglCreatePbufferSurface(display, config, surface_attrs.as_ptr());
            if gpu.surface.is_null() {
                return Err(egl_error("eglCreatePbufferSurface"));
            }
            let context_attrs = [0x3098, 3, 0x3038];
            gpu.context = eglCreateContext(display, config, null_mut(), context_attrs.as_ptr());
            if gpu.context.is_null()
                || eglMakeCurrent(display, gpu.surface, gpu.surface, gpu.context) == 0
            {
                return Err(egl_error("eglMakeCurrent"));
            }
            let shader = glCreateShader(0x91b9);
            let length = source.len() as i32;
            glShaderSource(shader, 1, &source.as_ptr().cast(), &length);
            glCompileShader(shader);
            let mut ok = 0;
            let mut log = [0u8; 4096];
            let mut written = 0;
            glGetShaderiv(shader, 0x8b81, &mut ok);
            if ok == 0 {
                glGetShaderInfoLog(
                    shader,
                    log.len() as i32,
                    &mut written,
                    log.as_mut_ptr().cast(),
                );
                return Err(format!(
                    "compute shader compile failed: {}",
                    String::from_utf8_lossy(&log[..written as usize])
                ));
            }
            let program = glCreateProgram();
            glAttachShader(program, shader);
            glLinkProgram(program);
            glDeleteShader(shader);
            glGetProgramiv(program, 0x8b82, &mut ok);
            if ok == 0 {
                glGetProgramInfoLog(
                    program,
                    log.len() as i32,
                    &mut written,
                    log.as_mut_ptr().cast(),
                );
                return Err(format!(
                    "compute shader link failed: {}",
                    String::from_utf8_lossy(&log[..written as usize])
                ));
            }
            glUseProgram(program);
            gpu.mode = glGetUniformLocation(program, c"mode".as_ptr());
            if gpu.mode < 0 {
                return Err("compute shader mode uniform missing".into());
            }
            glGenBuffers(N as i32, gpu.buffers.as_mut_ptr());
            check_gl("GLES setup")?;
            Ok(gpu)
        }
    }

    pub fn renderer(&self) -> Result<String, String> {
        unsafe {
            let ptr = glGetString(0x1f01);
            if ptr.is_null() {
                return Err("GLES renderer unavailable".into());
            }
            Ok(CStr::from_ptr(ptr).to_string_lossy().into_owned())
        }
    }

    pub fn upload_words(&mut self, slot: usize, data: &[u32], usage: u32) -> Result<(), String> {
        self.buffer(slot, size_of_val(data), data.as_ptr().cast(), usage)
    }

    pub fn upload_weights(&mut self, slot: usize, data: &[f32]) -> Result<(), String> {
        self.buffer(slot, size_of_val(data), data.as_ptr().cast(), STATIC_DRAW)
    }

    pub fn reserve(&mut self, slot: usize, words: usize, usage: u32) -> Result<(), String> {
        self.buffer(slot, words * 4, null(), usage)
    }

    fn buffer(
        &mut self,
        slot: usize,
        bytes: usize,
        data: *const c_void,
        usage: u32,
    ) -> Result<(), String> {
        let buffer = self.buffers[slot];
        unsafe {
            glBindBuffer(SSBO, buffer);
            glBufferData(SSBO, bytes as isize, data, usage);
            glBindBufferBase(SSBO, slot as u32, buffer);
        }
        check_gl("shader storage buffer allocation")?;
        self.sizes[slot] = bytes;
        Ok(())
    }

    pub fn dispatch(&self, mode: i32, elements: usize, readback: bool) {
        unsafe {
            glUniform1i(self.mode, mode);
            glDispatchCompute(elements.div_ceil(64) as u32, 1, 1);
            // Shader writes feed the next shader dispatch, and optionally a CPU map.
            glMemoryBarrier(0x2000 | if readback { 0x200 } else { 0 });
        }
    }

    pub fn finish(&self) -> Result<(), String> {
        unsafe { glFinish() };
        check_gl("compute dispatch")
    }

    pub fn read_words(&self, slot: usize, words: &mut [u32]) -> Result<(), String> {
        let bytes = size_of_val(words);
        assert!(bytes <= self.sizes[slot]);
        check_gl("compute dispatch")?;
        unsafe {
            glBindBuffer(SSBO, self.buffers[slot]);
            let mapped = glMapBufferRange(SSBO, 0, bytes as isize, 1);
            if mapped.is_null() {
                return Err("GPU buffer map failed".into());
            }
            // Use byte copying: the GPU produces the bit patterns, and any u32 is valid.
            std::ptr::copy_nonoverlapping(mapped.cast::<u8>(), words.as_mut_ptr().cast(), bytes);
            if glUnmapBuffer(SSBO) == 0 {
                return Err("GPU buffer contents became invalid".into());
            }
        }
        Ok(())
    }

    pub fn logit(&self, slot: usize) -> Result<f64, String> {
        let mut word = [0];
        self.read_words(slot, &mut word)?;
        let logit = f64::from(f32::from_bits(word[0]));
        if !logit.is_finite() {
            return Err("GPU logit is non-finite".into());
        }
        Ok(logit)
    }
}

impl<const N: usize> Drop for Compute<N> {
    fn drop(&mut self) {
        unsafe {
            eglMakeCurrent(self.display, null_mut(), null_mut(), null_mut());
            if !self.context.is_null() {
                eglDestroyContext(self.display, self.context);
            }
            if !self.surface.is_null() {
                eglDestroySurface(self.display, self.surface);
            }
            eglTerminate(self.display);
        }
    }
}

pub fn pack(bytes: &[u8]) -> Vec<u32> {
    bytes
        .chunks(4)
        .map(|chunk| {
            let mut word = [0; 4];
            word[..chunk.len()].copy_from_slice(chunk);
            u32::from_le_bytes(word)
        })
        .collect()
}

pub fn check_logit(cpu: f64, gpu: f64, tolerance: f64) -> Result<(), String> {
    if cpu.is_finite() && (cpu - gpu).abs() <= tolerance * cpu.abs().max(1.0) {
        Ok(())
    } else {
        Err("CPU and GPU logits differ beyond tolerance".into())
    }
}
