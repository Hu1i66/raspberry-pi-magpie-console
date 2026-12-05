"""Temperature-controlled PWM for a two-wire fan with an active-high driver."""

import argparse
import math
import signal
from pathlib import Path
from threading import Event

GPIO_PIN = 13  # BCM13, physical pin 33. Drives a MOSFET, never the fan directly.
CPU_TEMP = Path("/sys/class/thermal/thermal_zone0/temp")
START_TEMP = 50.0
STOP_TEMP = 47.0
FULL_TEMP = 59.0
INTERVAL = 2.0


def read_temperature():
    try:
        value = int(CPU_TEMP.read_text()) / 1000
        return value if 0 < value <= 125 else None
    except (OSError, ValueError):
        return None


def target_duty(temp, minimum, running=False):
    if temp is None:
        return 100.0
    if temp <= STOP_TEMP or (not running and temp < START_TEMP):
        return 0.0
    fraction = max(0.0, min(1.0, (temp - START_TEMP) / (FULL_TEMP - START_TEMP)))
    return minimum + (100.0 - minimum) * fraction


def next_duty(temp, minimum, applied):
    target = target_duty(temp, minimum, running=applied > 0)
    if target == 0 or applied == 0:
        return 100.0 if target else 0.0
    # Back off gradually to avoid audible oscillation near the thresholds.
    return max(target, applied - 8.0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Drive GPIO13 via the connected PWM driver")
    parser.add_argument("--min-duty", type=float, default=65, help="Lowest duty used while running (percent)")
    parser.add_argument("--frequency", type=int, default=100, help="PWM frequency in Hz, subject to fan compatibility")
    parser.add_argument("--temperature", type=float, help="Simulated CPU temperature for a read-only preview")
    args = parser.parse_args()
    if not 0 < args.min_duty <= 100 or not 1 <= args.frequency <= 1000:
        parser.error("min-duty must be in (0, 100] and frequency in [1, 1000]")
    if args.temperature is not None:
        if args.apply or not math.isfinite(args.temperature):
            parser.error("a simulated temperature requires read-only mode")
    if not args.apply:
        temp = read_temperature() if args.temperature is None else args.temperature
        reading = "unavailable" if temp is None else f"{temp:.1f} C"
        print(f"CPU {reading} · target duty {target_duty(temp, args.min_duty):.1f}% · dry-run")
        return

    import RPi.GPIO as gpio

    stopped = Event()

    def stop(_signum, _frame):
        stopped.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    gpio.setmode(gpio.BCM)
    gpio.setup(GPIO_PIN, gpio.OUT, initial=gpio.HIGH)
    pwm = gpio.PWM(GPIO_PIN, args.frequency)
    applied = 100.0
    pwm.start(applied)
    print("Fan startup at full duty", flush=True)
    try:
        while not stopped.wait(INTERVAL):
            temp = read_temperature()
            duty = next_duty(temp, args.min_duty, applied)
            if abs(duty - applied) >= 1.0 or (duty == 100.0 and applied != 100.0):
                pwm.ChangeDutyCycle(duty)
                applied = duty
                reading = "unavailable" if temp is None else f"{temp:.1f} C"
                print(f"CPU {reading} · duty {applied:.1f}%", flush=True)
    finally:
        pwm.stop()
        gpio.output(GPIO_PIN, gpio.HIGH)


if __name__ == "__main__":
    main()
