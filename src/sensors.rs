// ─── Sensores: dueño exclusivo del ADC ─────────────────────────────────────
// Patrón: un módulo posee el/los periférico(s), corre un loop de muestreo en
// su propia tarea, y publica el último valor en un estado compartido
// protegido por mutex. Quien consume (la consola, otro módulo) solo llama
// `get_status()` — nunca bloquea, nunca toca el ADC directamente.
//
// ┌── CUSTOMIZE PER PROJECT ─────────────────────────────────────────────────┐
// │ El sensor de temperatura interno del RP2040 es el único de fábrica; es   │
// │ un placeholder para demostrar el patrón. Para agregar un sensor propio   │
// │ (I2C, 1-Wire, otro canal ADC...):                                        │
// │  1. Súmale el/los pines a `SensorsResources` en resources.rs.            │
// │  2. Agrega su campo a `SensorState` y su lectura al loop de abajo.       │
// │ Si el sensor tiene una conversión lenta (1-Wire ronda los 750 ms) NO la  │
// │ hagas dentro de un handler de comando en console.rs — hazla acá, en el   │
// │ loop de esta tarea, y deja que la consola solo lea el último valor       │
// │ cacheado con get_status().                                               │
// └───────────────────────────────────────────────────────────────────────────┘

use core::cell::RefCell;
use embassy_rp::adc::{self, Adc, Channel};
use embassy_sync::blocking_mutex::Mutex as BlockingMutex;
use embassy_sync::blocking_mutex::raw::ThreadModeRawMutex;
use embassy_time::{Duration, Timer};

use crate::resources::SensorsResources;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SensorState {
    pub temperature_c: f32, // Temperatura interna, filtrada (EMA)
    pub raw_temp: u16,      // Valor crudo del ADC (12-bit, 0-4095)
    pub noise: Noise,       // Ruido del ADC sobre el sensor de temperatura
}

/// Ráfaga de NOISE_SAMPLES lecturas seguidas del sensor de temperatura, que en
/// unos ms no cambia: lo que varía entre ellas es ruido del ADC y de su
/// referencia (los 3,3 V de la fuente conmutada; ver la pata PS en board.rs).
/// Sirve en Pico y Pico W, sin cablear nada. Comando `ruido`.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Noise {
    pub min: u16,
    pub max: u16,
    pub mean_x10: u32, // media en décimas de cuenta
    pub sd_x100: u32,  // desviación estándar en centésimas de cuenta
    pub ps_pwm: bool,  // modo de la fuente durante la ráfaga
}

const NOISE_SAMPLES: u32 = 1000;

static STATUS: BlockingMutex<ThreadModeRawMutex, RefCell<SensorState>> =
    BlockingMutex::new(RefCell::new(SensorState {
        temperature_c: 0.0,
        raw_temp: 0,
        noise: Noise { min: 0, max: 0, mean_x10: 0, sd_x100: 0, ps_pwm: false },
    }));

/// Lee el último valor muestreado. No bloquea, no toca el ADC.
pub fn get_status() -> SensorState {
    STATUS.lock(|cell| *cell.borrow())
}

fn update_noise(noise: Noise) {
    STATUS.lock(|cell| cell.borrow_mut().noise = noise);
}

fn isqrt(n: u64) -> u64 {
    if n < 2 { return n; }
    let mut x = n;
    let mut y = x.div_ceil(2);
    while y < x { x = y; y = (x + n / x) / 2; }
    x
}

async fn measure_noise(adc: &mut Adc<'static, adc::Async>, ch: &mut Channel<'static>) -> Noise {
    let ps_pwm = crate::board::ps();
    let (mut min, mut max, mut sum, mut sum2) = (u16::MAX, 0u16, 0u64, 0u64);
    for _ in 0..NOISE_SAMPLES {
        let v = adc.read(ch).await.unwrap_or_default();
        min = min.min(v);
        max = max.max(v);
        sum += v as u64;
        sum2 += (v as u64) * (v as u64);
    }
    let n = NOISE_SAMPLES as u64;
    // var·n² = n·Σv² − (Σv)²; sd·100 = sqrt(var·10⁴)
    let var_n2 = n * sum2 - sum * sum;
    Noise {
        min,
        max,
        mean_x10: (sum * 10 / n) as u32,
        sd_x100: isqrt(var_n2 * 10_000 / (n * n)) as u32,
        ps_pwm,
    }
}

fn update_status(temperature_c: f32, raw_temp: u16) {
    STATUS.lock(|cell| {
        let mut s = cell.borrow_mut();
        s.temperature_c = temperature_c;
        s.raw_temp = raw_temp;
    });
}

// Fórmula de calibración del sensor de temperatura interno (RP2040 datasheet §4.9.5).
fn convert_to_celsius(raw_temp: u16) -> f32 {
    let temp = 27.0 - (raw_temp as f32 * 3.3 / 4096.0 - 0.706) / 0.001721;
    let sign = if temp < 0.0 { -1.0 } else { 1.0 };
    let rounded_temp_x10: i16 = ((temp * 10.0) + 0.5 * sign) as i16;
    (rounded_temp_x10 as f32) / 10.0
}

#[embassy_executor::task]
pub async fn sensors_task(r: SensorsResources) {
    // ADC en modo async: la tarea se suspende y el executor sigue trabajando
    // mientras la conversión corre; ADC_IRQ_FIFO la despierta al terminar.
    let mut adc = Adc::new(r.adc, crate::Irqs, adc::Config::default());
    let mut temp_channel = Channel::new_temp_sensor(r.temp_sensor);

    // Suavizado EMA (10%): sensores ADC en placas prototipo son ruidosos por
    // diseño (ver datasheet, ripple de alimentación por USB); sin filtro cada
    // lectura salta varios LSB entre muestras.
    let alpha: f32 = 0.1;
    let mut ema_temp_c: f32 = 25.0; // valor inicial razonable, no 0.0

    let mut tick: u32 = 0;
    loop {
        // Una ráfaga por segundo (cada 10 vueltas): ~1000 × 2 µs + la espera
        // async de cada una, unos ms en total.
        if tick.is_multiple_of(10) {
            update_noise(measure_noise(&mut adc, &mut temp_channel).await);
        }
        tick = tick.wrapping_add(1);

        let raw_temp: u16 = adc.read(&mut temp_channel).await.unwrap_or_default();
        let raw_temp_c = convert_to_celsius(raw_temp);
        ema_temp_c = (alpha * raw_temp_c) + ((1.0 - alpha) * ema_temp_c);

        update_status(ema_temp_c, raw_temp);

        Timer::after(Duration::from_millis(100)).await;
    }
}
