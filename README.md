# spscan-bench

Speedup of each change of the [secp256k1 SP-scan fork](https://github.com/pythcoiner/secp256k1_spscan),
measured through `bwk-sp`. Results: [REPORT.md](REPORT.md).

```bash
python3 run.py --setup            # pinned checkouts in work/
python3 run.py --build            # one binary per step of the fork, about 90 s
python3 run.py --case default     # 2 spend points, 1 thread
python3 run.py --case labels      # 11 spend points, 1 thread
python3 run.py --case threads     # 2 spend points, every CPU
```

Each case takes about a minute, prints its tables and writes the raw timings to `results/`.
Run one case at a time on an idle machine. `--cpu N` picks the core of the single thread
runs, 6 by default.

`--setup` clones `bwk`, `rust-miniscript` and `bip377-shrincs` from the sibling directories
(`SPSCAN_SOURCES` overrides the parent), their pinned revisions are not pushed yet. The fork
comes from GitHub.

- `src/main.rs`: the timed loop, over the public `bwk_sp::core::receiving::Receiver` API.
- `run.py`: the steps, the build and the comparison.
- `patches/bwk.patch`: lets `secp256k1_spscan-sys` compile another revision of the fork.
- `block_tweaks.txt`: tweaks per block of 2225 mainnet blocks.
