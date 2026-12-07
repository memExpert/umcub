/*
 * umcub example application, Black Pill (STM32F411CEU6): the console of
 * examples/common/umcub_example.h follows the bootloader's UART and RS485
 * settings. Independent console without a bootloader UART: USART1 PA9/PA10.
 *
 * Starts on the reset clock the bootloader leaves behind (HSI 16 MHz) and
 * switches to the 25 MHz crystal: HSI is only +-4 % over temperature (DS10314,
 * more after soldering), too far off for 115200 baud.
 */
#include "stm32f4xx.h"
#include "umcub_cfg.h"
#include "umcub_example.h"

#if UMCUB_CFG_TRANSPORT_UART
#define CONSOLE_INSTANCE UMCUB_CFG_UART_INSTANCE
#define CONSOLE_TX_PIN UMCUB_CFG_UART_TX_PIN
#define CONSOLE_RX_PIN UMCUB_CFG_UART_RX_PIN
#define CONSOLE_BAUD UMCUB_CFG_UART_BAUD
#define CONSOLE_DE_PIN UMCUB_CFG_UART_DE_PIN
#else
#define CONSOLE_INSTANCE 1
#define CONSOLE_TX_PIN UMCUB_PIN('A', 9, 7)
#define CONSOLE_RX_PIN UMCUB_PIN('A', 10, 7)
#define CONSOLE_BAUD 115200u
#define CONSOLE_DE_PIN UMCUB_PIN_NONE
#endif

#if CONSOLE_INSTANCE == 1
#define CONSOLE USART1
#define CONSOLE_CLOCK (RCC->APB2ENR)
#define CONSOLE_CLOCK_ENABLE RCC_APB2ENR_USART1EN
#elif CONSOLE_INSTANCE == 2
#define CONSOLE USART2
#define CONSOLE_CLOCK (RCC->APB1ENR)
#define CONSOLE_CLOCK_ENABLE RCC_APB1ENR_USART2EN
#elif CONSOLE_INSTANCE == 6
#define CONSOLE USART6
#define CONSOLE_CLOCK (RCC->APB2ENR)
#define CONSOLE_CLOCK_ENABLE RCC_APB2ENR_USART6EN
#else
#error "blackpill_app: console needs USART1, USART2 or USART6"
#endif

#define LED_PIN UMCUB_PIN('C', 13)

static GPIO_TypeDef *port_of(uint32_t pin)
{
    return (GPIO_TypeDef *)(GPIOA_BASE + UMCUB_PIN_PORT(pin) * (GPIOB_BASE - GPIOA_BASE));
}

static void pin_mode(uint32_t pin, unsigned mode)
{
    GPIO_TypeDef *gpio = port_of(pin);
    unsigned shift = 2u * UMCUB_PIN_NUM(pin);
    gpio->MODER = (gpio->MODER & ~(3u << shift)) | (mode << shift);
}

static void uart_pin_init(uint32_t pin, bool pull_up)
{
    GPIO_TypeDef *gpio = port_of(pin);
    unsigned num = UMCUB_PIN_NUM(pin);
    unsigned af_shift = 4u * (num % 8u);
    gpio->AFR[num / 8u] = (gpio->AFR[num / 8u] & ~(15u << af_shift)) | (UMCUB_PIN_AF(pin) << af_shift);
    gpio->PUPDR = (gpio->PUPDR & ~(3u << (2u * num))) | ((uint32_t)pull_up << (2u * num));
    pin_mode(pin, 2u);                   /* alternate function */
}

static void de(bool transmit)
{
#if CONSOLE_DE_PIN != UMCUB_PIN_NONE
    bool high = transmit == (UMCUB_CFG_UART_DE_ACTIVE != 0);
    port_of(CONSOLE_DE_PIN)->BSRR = (1u << UMCUB_PIN_NUM(CONSOLE_DE_PIN)) << (high ? 0u : 16u);
#else
    (void)transmit;
#endif
}

static volatile uint32_t ms;
void SysTick_Handler(void) { ms++; }
uint32_t ex_millis(void) { return ms; }

void ex_putc(char c)
{
    de(true);
    (void)CONSOLE->SR;                    /* read SR before writing DR to clear TC */
    CONSOLE->DR = (uint8_t)c;
    while (!(CONSOLE->SR & USART_SR_TC)) {
    }
    de(false);
}

bool ex_getc(uint8_t *c)
{
    uint32_t sr = CONSOLE->SR;
    if (sr & (USART_SR_RXNE | USART_SR_ORE | USART_SR_FE | USART_SR_NE)) {
        *c = (uint8_t)CONSOLE->DR;       /* SR then DR read clears the error flags too */
        return (sr & USART_SR_RXNE) && !(sr & (USART_SR_FE | USART_SR_NE));     /* an error: noise, not a key */
    }
    return false;
}

void ex_led_toggle(void)
{
#if CONSOLE_DE_PIN != LED_PIN
    port_of(LED_PIN)->ODR ^= 1u << UMCUB_PIN_NUM(LED_PIN);
#endif
}
void ex_watchdog_feed(void) { IWDG->KR = 0xAAAAu; }

int main(void)
{
    /* HSE 25 MHz as SYSCLK (no PLL, 0 wait states up to 30 MHz); stays on
     * HSI 16 MHz, the reset clock the bootloader restored, without a crystal. */
    SystemCoreClock = 16000000u;
    RCC->CR |= RCC_CR_HSEON;
    for (uint32_t n = 0; n < 500000u; n++) {
        if (RCC->CR & RCC_CR_HSERDY) {
            RCC->CFGR = (RCC->CFGR & ~RCC_CFGR_SW) | RCC_CFGR_SW_HSE;
            while ((RCC->CFGR & RCC_CFGR_SWS) != RCC_CFGR_SWS_HSE) {
            }
            SystemCoreClock = 25000000u;
            break;
        }
    }
    SysTick_Config(SystemCoreClock / 1000u);

    uint32_t gpio_clocks = (RCC_AHB1ENR_GPIOAEN << UMCUB_PIN_PORT(LED_PIN)) |
                          (RCC_AHB1ENR_GPIOAEN << UMCUB_PIN_PORT(CONSOLE_TX_PIN)) |
                          (RCC_AHB1ENR_GPIOAEN << UMCUB_PIN_PORT(CONSOLE_RX_PIN));
#if CONSOLE_DE_PIN != UMCUB_PIN_NONE
    gpio_clocks |= RCC_AHB1ENR_GPIOAEN << UMCUB_PIN_PORT(CONSOLE_DE_PIN);
#endif
    RCC->AHB1ENR |= gpio_clocks;
    (void)RCC->AHB1ENR;
    CONSOLE_CLOCK |= CONSOLE_CLOCK_ENABLE;
    (void)CONSOLE_CLOCK;
#if CONSOLE_DE_PIN != LED_PIN
    pin_mode(LED_PIN, 1u);              /* output */
#endif
#if CONSOLE_DE_PIN != UMCUB_PIN_NONE
    de(false);
    pin_mode(CONSOLE_DE_PIN, 1u);       /* start in receive mode */
#endif
    uart_pin_init(CONSOLE_TX_PIN, false);
    uart_pin_init(CONSOLE_RX_PIN, true);
    CONSOLE->BRR = (SystemCoreClock + CONSOLE_BAUD / 2u) / CONSOLE_BAUD;
    CONSOLE->CR1 = USART_CR1_TE | USART_CR1_RE | USART_CR1_UE;

    ex_run("Black Pill F411");
}

/* Linked with -nostartfiles: __libc_init_array still calls these. */
void _init(void) {}
void _fini(void) {}
