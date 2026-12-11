# Simulated amplifier (DUT) model

The device under test is a numerical model in `src/rftest/sim/dut.py`. It is
**behavioural**: it reproduces the effects the test suite measures (gain,
flatness, compression, harmonics, noise) with plausible magnitudes for a small
2 GHz gain block. It is not derived from, or validated against, any real part.
The purpose is to give the test software something realistic to measure.

All powers are in dBm, gains in dB, frequencies in Hz.

## 1. Small-signal gain versus frequency

$$
G(f) = G_0 + A_r \sin\!\left(\frac{2\pi (f - f_c)}{T_r} + \phi_r\right)
       - 10\log_{10}\!\left(1 + x^{2n}\right),
\qquad x = \frac{f - f_c}{B_{3\,\mathrm{dB}}/2}
$$

* $G_0$: gain at band centre $f_c$.
* $A_r$, $T_r$, $\phi_r$: amplitude, period and phase of a sinusoidal ripple,
  standing in for the mismatch ripple of a real amplifier.
* The last term is a Butterworth-shaped roll-off of order $n$ with a
  $-3$ dB bandwidth $B_{3\,\mathrm{dB}}$.

## 2. Compression (Rapp model)

With the uncompressed (linear) output $P_\mathrm{lin} = P_\mathrm{in} + G(f)$,
the Rapp AM/AM model with smoothness $p$ and saturation power $P_\mathrm{sat}$
written in power terms is

$$
P_\mathrm{out} = P_\mathrm{lin} - \frac{10}{p}\log_{10}\!\left(1 + 10^{\,p\,(P_\mathrm{lin} - P_\mathrm{sat})/10}\right).
$$

Gain compression is $P_\mathrm{lin} - P_\mathrm{out}$. Setting it to 1 dB and
solving gives a closed form for the output 1 dB compression point, which the
tests use as ground truth:

$$
P_\mathrm{1dB,out} = P_\mathrm{sat} + \frac{10}{p}\log_{10}\!\left(10^{\,p/10} - 1\right) - 1.
$$

With $p = 2$ this is $P_\mathrm{sat} - 2.16$ dB.

## 3. Harmonics

A memoryless polynomial $y = a_1 x + a_2 x^2 + a_3 x^3$ driven by a tone
produces a 2nd harmonic whose level rises 2 dB per dB of fundamental and a 3rd
harmonic that rises 3 dB per dB. The model expresses this through harmonic
output intercept points $\mathrm{OIP}_2$ and $\mathrm{OIP}_3$:

$$
P_{H2} = 2P_\mathrm{out} - \mathrm{OIP}_2,
\qquad
P_{H3} = 3P_\mathrm{out} - 2\,\mathrm{OIP}_3,
$$

so the levels relative to the carrier are

$$
H_2\,[\mathrm{dBc}] = P_\mathrm{out} - \mathrm{OIP}_2,
\qquad
H_3\,[\mathrm{dBc}] = 2\,(P_\mathrm{out} - \mathrm{OIP}_3).
$$

Simplifications: the harmonics are referenced to the (compressed) fundamental
output; the amplifier's gain at $2f$ and $3f$, and any phase relationships, are
ignored.

## 4. Noise floor

The output noise density is thermal noise plus the noise figure, amplified:

$$
N_\mathrm{out} = -174\ \mathrm{dBm/Hz} + \mathrm{NF} + G(f).
$$

It is treated as white (the value at the stimulus frequency is used for the
whole span). The spectrum analyzer adds its own noise floor (DANL,
$-150$ dBm/Hz) and integrates both over its resolution bandwidth.

## 5. Nominal values and unit-to-unit variation

| Parameter | Symbol | Nominal | Std. dev. across units |
|---|---|---|---|
| Centre gain | $G_0$ | 20.0 dB | 0.25 dB |
| Band centre | $f_c$ | 2.0 GHz | none |
| −3 dB bandwidth | $B_{3\,\mathrm{dB}}$ | 700 MHz | none |
| Roll-off order | $n$ | 3 | none |
| Ripple amplitude | $A_r$ | 0.15 dB | 0.04 dB (absolute value taken) |
| Ripple period | $T_r$ | 150 MHz | none |
| Ripple phase | $\phi_r$ | uniform in $[0, 2\pi)$ | |
| Saturation power | $P_\mathrm{sat}$ | 18.0 dBm | 0.3 dB |
| Rapp smoothness | $p$ | 2 | none |
| 2nd-harmonic intercept | $\mathrm{OIP}_2$ | 45 dBm | 1.0 dB |
| 3rd-harmonic intercept | $\mathrm{OIP}_3$ | 32 dBm | 0.8 dB |
| Noise figure | NF | 4.0 dB | 0.2 dB |

Varied parameters are drawn from normal distributions. The random generator
for a unit is seeded with the first 8 bytes of
`SHA-256("<lot_seed>:<serial>")`, so a serial number always produces the same
unit. (Python's built-in `hash()` is salted per process and is deliberately
not used.)

## 6. Injectable faults

| Fault | Effect |
|---|---|
| `low_gain` | $G_0$ lowered by 3 dB |
| `excess_harmonics` | $\mathrm{OIP}_2$ lowered by 15 dB, $\mathrm{OIP}_3$ by 10 dB |
| `early_compression` | $P_\mathrm{sat}$ lowered by 5 dB |
| `dead` | no output signal; only thermal noise at the output |

Faults are applied after the per-unit variation, so a faulty unit still has
its own random spread.

## 7. Station cables (`rftest-sim --cables`)

Each cable's loss in dB at frequency $f$ (in GHz) is

$$L(f) = L_c + a\sqrt{f} + b f$$

with a fixed connector loss $L_c$, conductor (skin-effect) loss growing as
$\sqrt{f}$ and dielectric loss growing as $f$.

| Cable | $L_c$ | $a$ | $b$ | Loss at 2 GHz |
|---|---|---|---|---|
| Generator → DUT input | 0.3 dB | 0.9 dB | 0.05 dB/GHz | 1.67 dB |
| DUT output → analyzer | 0.4 dB | 1.2 dB | 0.08 dB/GHz | 2.26 dB |

The input cable lowers the stimulus before the DUT. The output cable lowers
every output tone at that tone's own frequency, so harmonics lose more than
the fundamental. The noise density is passed through unchanged, because a
passive cable at room temperature cannot pull noise below thermal. Without
`--cables` both losses are 0. `cal/sim_cables.csv` samples $L(f)$ every
50 MHz from 50 MHz to 7.5 GHz.
