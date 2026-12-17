// ─── La placa: LED y modo de la fuente conmutada (pata PS) ─────────────────
// Lo que cambia entre una Pico y una Pico W vive acá y en `BoardResources`
// (resources.rs); el resto del firmware no sabe en cuál corre.
//
// | | Pico | Pico W (`--features pico-w`) |
// |---|---|---|
// | LED | GPIO25 del RP2040 | GPIO 0 del chip inalámbrico CYW43 |
// | PS de la fuente | GPIO23 | GPIO 1 del CYW43 (el GPIO23 lo alimenta) |
//
// **La pata PS** elige el modo de la fuente conmutada que da los 3,3 V. Abajo
// (lo que deja el reset) trabaja en PFM: a poca carga da pulsos esporádicos y
// el rizado se ve en el ADC, que usa esos 3,3 V de referencia. Arriba, PWM:
// rizado parejo y menor, a cambio de unos mA más. Por eso arranca ARRIBA, y la
// consola la mueve con `ps 0` / `ps 1` y mide el efecto con `ruido`.
// Medido el 17-dic-2026 en la Pico W del detector de picos (rapo/medidas-energia),
// ruido del ADC sin señal: PS abajo 1,93 V RMS de red, PS arriba 1,53–1,60.
// En una Pico (GPIO23): ver README § «La pata PS».
//
// **El LED** late a 1 Hz mientras el executor corre: si se queda fijo o
// apagado, el firmware no está vivo (o, en la Pico W, el CYW43 no levantó).
//
// En la Pico W el CYW43 se levanta con su firmware (`cyw43-firmware/`, licencia
// al lado) pero SIN WiFi, sólo para mover sus GPIO. Usa PIO0 y los DMA 2 y 3.

use embassy_sync::blocking_mutex::raw::ThreadModeRawMutex;
use embassy_sync::signal::Signal;
use embassy_time::{Duration, Ticker};
use portable_atomic::{AtomicBool, Ordering};

use crate::resources::BoardResources;

pub const NAME: &str = if cfg!(feature = "pico-w") { "Pico W" } else { "Pico" };

static PS: AtomicBool = AtomicBool::new(true);
static PS_CHANGE: Signal<ThreadModeRawMutex, bool> = Signal::new();
/// En la Pico W, el CYW43 respondió y sus GPIO obedecen. En la Pico, siempre.
static READY: AtomicBool = AtomicBool::new(!cfg!(feature = "pico-w"));

/// Estado pedido de la pata PS (true = PWM).
pub fn ps() -> bool {
    PS.load(Ordering::Relaxed)
}

/// Pide el modo de la fuente; lo aplica board_task en ≤ 500 ms.
pub fn set_ps(pwm: bool) {
    PS.store(pwm, Ordering::Relaxed);
    PS_CHANGE.signal(pwm);
}

pub fn ready() -> bool {
    READY.load(Ordering::Relaxed)
}

#[cfg(not(feature = "pico-w"))]
#[embassy_executor::task]
pub async fn board_task(r: BoardResources, _spawner: embassy_executor::Spawner) {
    use embassy_rp::gpio::{Level, Output};
    let mut led = Output::new(r.led, Level::Low);
    let mut ps = Output::new(r.ps, Level::from(ps()));
    let mut ticker = Ticker::every(Duration::from_millis(500));
    loop {
        if let Some(pwm) = PS_CHANGE.try_take() {
            ps.set_level(Level::from(pwm));
        }
        led.toggle();
        ticker.next().await;
    }
}

#[cfg(feature = "pico-w")]
type Spi = cyw43::SpiBus<embassy_rp::gpio::Output<'static>, cyw43_pio::PioSpi<'static, embassy_rp::peripherals::PIO0, 0>>;

#[cfg(feature = "pico-w")]
#[embassy_executor::task]
async fn cyw43_task(runner: cyw43::Runner<'static, Spi, cyw43::Cyw43439>) -> ! {
    runner.run().await
}

#[cfg(feature = "pico-w")]
#[embassy_executor::task]
pub async fn board_task(r: BoardResources, spawner: embassy_executor::Spawner) {
    use cyw43::aligned_bytes;
    use cyw43_pio::{DEFAULT_CLOCK_DIVIDER, PioSpi};
    use embassy_rp::dma;
    use embassy_rp::gpio::{Level, Output};
    use embassy_rp::pio::Pio;
    use static_cell::StaticCell;

    let fw = aligned_bytes!("../cyw43-firmware/43439A0.bin");
    let clm = aligned_bytes!("../cyw43-firmware/43439A0_clm.bin");
    let nvram = aligned_bytes!("../cyw43-firmware/nvram_rp2040.bin");

    let pwr = Output::new(r.pwr, Level::Low);
    let cs = Output::new(r.cs, Level::High);
    let mut pio = Pio::new(r.pio, crate::Irqs);
    let spi = PioSpi::new(
        &mut pio.common, pio.sm0, DEFAULT_CLOCK_DIVIDER, pio.irq0, cs, r.dio, r.clk,
        dma::Channel::new(r.dma_tx, crate::Irqs), dma::Channel::new(r.dma_rx, crate::Irqs),
    );
    static STATE: StaticCell<cyw43::State> = StaticCell::new();
    let (_net, mut control, runner) = cyw43::new(STATE.init(cyw43::State::new()), pwr, spi, fw, nvram).await;
    spawner.spawn(cyw43_task(runner).unwrap());
    control.init(clm).await;
    // Sin WiFi el chip no transmite; PowerSave lo deja dormir entre órdenes.
    control.set_power_management(cyw43::PowerManagementMode::PowerSave).await;
    control.gpio_set(1, ps()).await;
    READY.store(true, Ordering::Relaxed);

    let mut on = false;
    let mut ticker = Ticker::every(Duration::from_millis(500));
    loop {
        if let Some(pwm) = PS_CHANGE.try_take() {
            control.gpio_set(1, pwm).await;
        }
        on = !on;
        control.gpio_set(0, on).await;
        ticker.next().await;
    }
}
