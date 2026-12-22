# bwk-sp scan: speedup per change of the secp256k1 fork, and comparison with spdk

2026-12-22, bwk `36cdbcb7`, fork `ba91606`, base `eef27eb` (upstream silentpayments module).

## Result

The fork makes the candidate derivation of a `bwk-sp` scan **2.05x** faster than mainline
secp256k1 on one thread (71.4 to 34.8 µs per tweak), **1.93x** on 20 threads, with the
default wallet (2 spend points: spend key and change label). With 9 more labels it is
**6.8x**.

Default wallet, one thread, calls made the way `bwk-sp` can make them at each step:

| # | change | commit | µs/tweak | speedup of the step | vs mainline |
|---|---|---|---|---|---|
| 0 | mainline, no fork | | 71.4 | | 1.00x |
| 1 | spend points entry, constant time | `0f20447` | 92.2 | 0.77x | 0.77x |
| 2 | variable-time ECDH | `66374a2` | 81.4 | 1.14x | 0.88x |
| 3 | one ECDH and one `t_0 * G` per tweak | `381297f` | 48.0 | **1.70x** | 1.49x |
| 4 | batch inversion of a tweak's candidates | `b5f76e2` | 47.4 | 1.01x | 1.51x |
| 5 | batch entry point | `426c5e0` | 38.4 | **1.23x** | 1.86x |
| 6 | inversions batched across tweaks | `ba91606`, part 1 | 35.5 | 1.08x | 2.02x |
| 7 | 6-lane lockstep ECDH | `ba91606`, part 2 | 34.8 | 1.02x | 2.05x |

- Steps 3 and 5 bring most of the gain.
- Step 1 alone is a loss. It is the API the next steps build on, and it repeats the ECDH for
  each spend point, which step 3 removes.
- Against upstream spdk, a full mainnet scan takes **1.28x** less time on 20 CPUs and
  **2.18x** less on 4, for 4.6x and 2.7x less CPU time. See [bwk-sp vs spdk](#bwk-sp-vs-spdk).
- Step 7 is the smallest gain with a visible cost: about 50 lines of hand-written ecmult for
  2%. On 20 threads its quartiles include 1.00x.

## Each change

**1. Spend points entry (`0f20447`).** Takes the precomputed spend points and returns one
candidate per point. For each point it redoes the ECDH, the hash and `t_0 * G`. Mainline
`bwk-sp` does the ECDH once per tweak, hence the loss, which grows with the labels (0.59x at
11 points).

**2. Variable-time ECDH (`66374a2`).** The commit only adds the function, `0f20447` is its
first caller. It is measured as `0f20447` against `0f20447` with the constant-time call put
back. It saves 10.9 µs per tweak at 2 points, for 2 ECDH, so about 5.4 µs per ECDH. On the
final code, with one ECDH per tweak, that would be about 1.16x (estimate, not measured).

**3. Reuse of `t_0 * G` (`381297f`).** ECDH, hash and generator multiplication run once per
tweak, then one point addition per spend point. The gain scales with the spend points: 1.85x
in the kernel at 2 points, 7.3x at 11.

**4. Candidate inversion (`b5f76e2`).** One field inversion per tweak instead of one per
candidate. With 2 candidates there is one inversion to save: 1.01x. At 11 points: 1.24x.

**5. Batch entry (`426c5e0`).** The kernel does the same work (1.00x). The gain is the per
call setup that `bwk-sp` pays once per 32 tweaks instead of once per tweak: a secp context
creation, the parsing of the spend points and the allocations, about 9 µs per tweak.

**6. Inversions across tweaks (`ba91606`, part 1).** The shared secrets of a chunk of 32
tweaks share one inversion, and so do each 64 candidates. 1.08x at 2 points, 1.07x at 11.

**7. Lockstep ECDH (`ba91606`, part 2).** 6 ECDH advance together and share the scalar
decomposition of the scan key. 1.02x.

## All measures

"Step" is the median over the rounds of the ratio to the previous line, quartiles in
brackets.

### Kernel only

The same batch call for every step. For steps 1 to 4 the shim loops over the tweaks in C, so
the setup cost is the same everywhere and step 5 shows no gain.

| step | 2 points, ns/tweak | step | vs mainline | 11 points, ns/tweak | step | vs mainline |
|---|---|---|---|---|---|---|
| 0 mainline | 71431 | | 1.00x | 263665 | | 1.00x |
| 1 spend points | 83272 | 0.859x (0.856..0.869) | 0.86x | 449903 | 0.586x (0.474..0.590) | 0.59x |
| 2 vartime | 72395 | 1.153x (1.148..1.165) | 0.99x | 383303 | 1.164x (1.152..1.215) | 0.68x |
| 3 reuse `t_0 * G` | 39008 | 1.852x (1.832..1.860) | 1.83x | 52410 | 7.314x (7.293..7.950) | 5.04x |
| 4 candidate inversion | 38402 | 1.016x (1.015..1.016) | 1.86x | 42228 | 1.241x (1.209..1.244) | 6.17x |
| 5 batch entry | 38446 | 0.999x (0.998..1.001) | 1.86x | 42235 | 1.000x (0.999..1.027) | 6.17x |
| 6 tweak inversions | 35457 | 1.084x (1.084..1.085) | 2.02x | 39454 | 1.070x (1.048..1.073) | 6.62x |
| 7 lockstep | 34761 | 1.020x (1.019..1.021) | 2.05x | 38714 | 1.019x (1.018..1.166) | 6.81x |

### bwk-sp path, 2 spend points

One FFI call per tweak for steps 1 to 4, one per 32 tweaks from step 5. On 20 threads the
time is wall clock divided by tweaks, blocks being spread over the threads like in the scan.

| step | 1 thread, ns/tweak | step | vs mainline | 20 threads, ns/tweak | step | vs mainline |
|---|---|---|---|---|---|---|
| 0 mainline | 71431 | | 1.00x | 12285 | | 1.00x |
| 1 spend points | 92220 | 0.774x (0.772..0.786) | 0.77x | 15610 | 0.779x (0.769..0.794) | 0.78x |
| 2 vartime | 81367 | 1.136x (1.133..1.144) | 0.88x | 13912 | 1.128x (1.116..1.151) | 0.89x |
| 3 reuse `t_0 * G` | 47962 | 1.696x (1.689..1.702) | 1.49x | 8194 | 1.696x (1.640..1.725) | 1.51x |
| 4 candidate inversion | 47352 | 1.013x (1.012..1.015) | 1.51x | 7867 | 1.044x (1.022..1.087) | 1.57x |
| 5 batch entry | 38446 | 1.231x (1.231..1.233) | 1.86x | 6662 | 1.182x (1.164..1.208) | 1.85x |
| 6 tweak inversions | 35457 | 1.084x (1.084..1.085) | 2.02x | 6472 | 1.029x (1.019..1.040) | 1.90x |
| 7 lockstep | 34761 | 1.020x (1.019..1.021) | 2.05x | 6391 | 1.016x (0.997..1.067) | 1.93x |

The mainnet range 940000 to 957794 holds 677119 tweaks (dust limit 600). At the 20 thread
rates above, deriving its candidates takes 8.3 s with mainline and 4.3 s with the fork
(projection). A full scan also fetches and matches filters, so it gains less.

## bwk-sp vs spdk

Full scans against a mainnet Blindbit oracle on the local network (1 Gb/s, 0.2 ms), blocks
940000 to 944999, 72623 tweaks, dust limit 600. Medians of 5 rounds, ratios are taken
within a round, min and max in brackets.

| | spdk | bwk-sp | spdk / bwk-sp |
|---|---|---|---|
| **20 CPUs** | | | |
| wall time | 6.4 s | 5.1 s | **1.28x** (1.06..1.40) |
| CPU time | 36.9 s | 8.0 s | **4.64x** (4.01..4.73) |
| peak memory | 23 MB | 109 MB | 0.21x (0.21..0.23) |
| **4 CPUs** (2 P-cores) | | | |
| wall time | 7.6 s | 3.6 s | **2.18x** (1.95..2.28) |
| CPU time | 18.7 s | 6.8 s | **2.74x** (2.71..2.75) |
| peak memory | 23 MB | 32 MB | 0.71x (0.70..0.72) |

bwk-sp scans in two passes:

| | 20 CPUs | 4 CPUs |
|---|---|---|
| receive: tweaks, new outputs filter, candidates | 1.27 s (1.16..1.30) | 1.60 s (1.59..1.62) |
| spend: spent outputs filter | 3.76 s (3.20..4.75) | 1.95 s (1.79..2.10) |

- **The spend pass limits bwk-sp, and it is slower with more CPUs.** bwk-sp opens 12
  connections per CPU, 240 here and 48 on 4 CPUs. The oracle serves about 2000 to 2700
  filters per second whatever the concurrency, and at 240 connections 1 reply in 100 takes
  about 500 ms. The spend pass consumes the filters in height order, so a late one holds the
  others back, while the receive pass takes them in any order. This explanation fits the
  timings but was not isolated. A lower concurrency for the spend pass is worth a try.
- **A wallet without coins skips the spend pass.** The bench plants a fake coin to force it.
  The receive pass alone is about 5x faster than the spdk scan on both setups. spdk always
  downloads the spent filters.
- **The gap is wider than the 2x of the fork.** The rest comes from the scanner: bwk-sp
  spreads whole blocks over the threads, spdk processes them one by one and spreads the tweaks
  of each.
- **bwk-sp uses more memory**, which grows with its connections.
- **A slow link hides the difference.** Over a 90 ms link, on 500 to 1000 blocks, both took
  about the same time, 1.6 to 4 s, bwk-sp still using about 3x less CPU.

spdk is `cygnet3/spdk` at `8394a0cf`, with its default features, so multi-threaded (`rayon`),
mainline secp256k1 and 200 requests in flight. Both use the benches of bwk, `spdk_sync_bench`
and `sp_sync_bench`, with the same watch-only keys. A first scan, not counted, fills the caches
of the oracle, then the order alternates every round. Wall time is the one of the scan, CPU
time and memory are those of the process. The oracle also runs other services.

## Method of the fork measures

- One binary per step, same Rust code, only the C sources of the fork change.
- Baseline: `calculate_ecdh_shared_secret` and `get_spks_from_shared_secret`, the mainline
  secp256k1 0.29 path `bwk-sp` still uses to recover a match. It is constant time, as mainline
  exposes no variable-time ECDH.
- Workload: real tweaks per block, 1 block in 8 of that mainnet range (mean 39 per block).
  Blocks are cut in chunks of 32 as in the scan, so many chunks are partial. The
  single thread cases use 1 in 16 of those blocks, taken in size order. The tweaks themselves
  are generated.
- The steps run one after the other in each round, in reverse order every other round, and
  ratios are taken within a round. 15 rounds, 7 for the 11 points case.
- Every step returned the same candidates as mainline, `run.py` fails otherwise.

## Limits

- The gain of a step depends on the ones before it, the order is the one of the fork.
- Steps 1 and 6 are not commits: `run.py` rebuilds them by undoing one call of `0f20447` and
  of `ba91606`.
- The machine was not idle, a VM was running. Trust the ratios more than the absolute times,
  and the 20 thread ratios less than the single thread ones.
- One CPU only: i7-13700H (single thread runs pinned to a P-core), x86_64, gcc 14.2.0,
  rustc 1.88.0, governor `powersave`, turbo on. The lockstep in particular may behave
  differently on ARM.
- One oracle only for the spdk comparison, and it limits the scans: another one may give
  another ratio.
