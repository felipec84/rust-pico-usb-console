// ─── Reparto de periféricos por subsistema ─────────────────────────────────
// `embassy_rp::init()` devuelve un único `Peripherals` que es dueño de TODOS
// los pines y periféricos del chip. En vez de ir sacando campos sueltos
// (`p.USB`, `p.ADC`, `p.PIN_16`, ...) a mano dentro de `main()` —lo que obliga
// a que `main` conozca el pinout de cada subsistema—, el macro
// `assign_resources!` parte `Peripherals` en grupos con nombre, uno por
// módulo.
//
// Cómo se usa (ver main.rs):
//
//     let p = embassy_rp::init(Default::default());
//     let r = split_resources!(p);
//     spawner.spawn(sensors::sensors_task(r.sensors).unwrap());
//
// Cada campo de `r` es el struct del grupo (p. ej. `SensorsResources`), y cada
// campo DENTRO de ese struct es un `Peri<'static, peripherals::XXX>` — el
// mismo tipo que tendría `p.XXX`, solo que movido a un struct con nombre.
//
// ┌── CUSTOMIZE PER PROJECT ────────────────────────────────────────────────┐
// │ Agrega acá un grupo por cada subsistema nuevo, con los pines que ese    │
// │ módulo va a poseer en exclusiva. Que el reparto esté declarado en un    │
// │ solo archivo es lo que hace que un conflicto de pines sea evidente a    │
// │ simple vista — y, si asignas el mismo pin dos veces, no compila.        │
// └─────────────────────────────────────────────────────────────────────────┘

use assign_resources::assign_resources;
use embassy_rp::Peri;
use embassy_rp::peripherals;

assign_resources! {
    // Consola USB-CDC (console.rs) + identidad y supervisión del equipo:
    // el periférico USB, la flash (de donde sale el ID único que se reporta
    // como número de serie USB — ver main.rs) y el watchdog (watchdog.rs).
    usb_console: UsbConsoleResources {
        usb: USB,
        flash: FLASH,
        watchdog: WATCHDOG,
    }

    // Sensores analógicos (sensors.rs): el ADC y el sensor de temperatura
    // interno del RP2040. Para agregar entradas analógicas propias, súmalas
    // acá (p. ej. `presion: PIN_26`) y créales un `adc::Channel` en la tarea.
    sensors: SensorsResources {
        adc: ADC,
        temp_sensor: ADC_TEMP_SENSOR,
    }
}

// ─── La placa (board.rs): fuera de assign_resources! a propósito ───────────
// Sus patas cambian entre Pico y Pico W, y assign_resources! no admite #[cfg]
// en un campo (el atributo llega al struct pero no a split_resources!). Como
// split_resources!(p) mueve campo por campo, lo que no nombra sigue en `p`, y
// split_board!(p) lo toma después. Las patas son de la PLACA, no elegibles.
#[cfg(not(feature = "pico-w"))]
pub struct BoardResources {
    pub led: Peri<'static, peripherals::PIN_25>,
    pub ps: Peri<'static, peripherals::PIN_23>,
}
#[cfg(not(feature = "pico-w"))]
#[macro_export]
macro_rules! split_board {
    ($p:ident) => {
        BoardResources { led: $p.PIN_25, ps: $p.PIN_23 }
    };
}

// Pico W: el CYW43 por un SPI de PIO. 23 alimentación, 24 datos, 25 selección,
// 29 reloj (por eso, en la Pico W, el ADC3 = VSYS/3 no se puede leer).
#[cfg(feature = "pico-w")]
pub struct BoardResources {
    pub pwr: Peri<'static, peripherals::PIN_23>,
    pub dio: Peri<'static, peripherals::PIN_24>,
    pub cs: Peri<'static, peripherals::PIN_25>,
    pub clk: Peri<'static, peripherals::PIN_29>,
    pub pio: Peri<'static, peripherals::PIO0>,
    pub dma_tx: Peri<'static, peripherals::DMA_CH2>,
    pub dma_rx: Peri<'static, peripherals::DMA_CH3>,
}
#[cfg(feature = "pico-w")]
#[macro_export]
macro_rules! split_board {
    ($p:ident) => {
        BoardResources {
            pwr: $p.PIN_23, dio: $p.PIN_24, cs: $p.PIN_25, clk: $p.PIN_29,
            pio: $p.PIO0, dma_tx: $p.DMA_CH2, dma_rx: $p.DMA_CH3,
        }
    };
}
