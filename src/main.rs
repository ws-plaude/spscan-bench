//! Times one candidate-spk derivation path of the linked secp256k1 SP-scan fork over
//! real mainnet block sizes. `run.py` builds this binary once per
//! step of the fork and compares the runs.
//!
//! Usage: `spscan-bench <mainline|per-call|batch> <labels> <threads> <passes> <file>`
//!
//! - `mainline`: no fork, the rust-secp256k1 path bwk-sp keeps for match recovery.
//! - `per-call`: one FFI call per tweak.
//! - `batch`: the production scan path, one FFI call per chunk of 32 tweaks.
//!
//! `file` holds one tweak count per block. Prints `<ns per tweak of each pass> <digest>`,
//! the digest being an order-independent sum over the candidates of a block.

use std::{
    sync::atomic::{AtomicU64, AtomicUsize, Ordering},
    thread,
    time::Instant,
};

use bitcoin_hashes::{sha256, Hash};
use bwk_address::sp::Network;
use bwk_sp::core::{
    receiving::{calculate_ecdh_shared_secret, Label, Receiver},
    secp256k1::{PublicKey, Secp256k1, SecretKey},
    SpVersion,
};

/// `CANDIDATE_TWEAK_CHUNK` of the scan.
const CHUNK: usize = 32;

/// Distinct tweaks, reused across the blocks: the cost does not depend on their value.
const TWEAKS: usize = 2048;

fn key(domain: &str, i: usize) -> SecretKey {
    let hash = sha256::Hash::hash(format!("{domain}-{i}").as_bytes());
    SecretKey::from_slice(hash.as_byte_array()).expect("valid seckey")
}

fn digest(spk: &[u8; 34]) -> u64 {
    let mut word = [0u8; 8];
    word.copy_from_slice(&spk[2..10]);
    u64::from_le_bytes(word)
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [mode, labels, threads, passes, file] = args.as_slice() else {
        panic!("usage: <mainline|per-call|batch> <labels> <threads> <passes> <file>");
    };
    let labels: u32 = labels.parse().expect("labels");
    let threads: usize = threads.parse().expect("threads");
    let passes: usize = passes.parse().expect("passes");

    let secp = Secp256k1::new();
    let scan_key = key("scan", 0);
    let mut receiver = Receiver::new(
        SpVersion::V0,
        PublicKey::from_secret_key(&secp, &scan_key),
        PublicKey::from_secret_key(&secp, &key("spend", 0)),
        Label::new(scan_key, 0),
        Network::Regtest,
    )
    .expect("receiver");
    for m in 1..=labels {
        receiver.add_label(Label::new(scan_key, m)).expect("label");
    }
    let spend_points = receiver.candidate_spend_points().expect("spend points");

    let tweaks: Vec<[u8; 33]> = (0..TWEAKS)
        .map(|i| PublicKey::from_secret_key(&secp, &key("tweak", i)).serialize())
        .collect();
    let mut n = 0;
    let blocks: Vec<Vec<[u8; 33]>> = std::fs::read_to_string(file)
        .expect("block sizes")
        .lines()
        .map(|line| {
            let count: usize = line.parse().expect("tweak count");
            n += count;
            (n - count..n).map(|i| tweaks[i % TWEAKS]).collect()
        })
        .collect();

    let scan_block = |tweaks: &[[u8; 33]]| -> u64 {
        let mut sum = 0u64;
        let mut add = |spk: &[u8; 34]| sum = sum.wrapping_add(digest(spk));
        match mode.as_str() {
            "mainline" => {
                for tweak in tweaks {
                    let tweak = PublicKey::from_slice(tweak).expect("tweak");
                    let secret = calculate_ecdh_shared_secret(&tweak, &scan_key);
                    let spks = receiver.get_spks_from_shared_secret(secret).expect("spks");
                    spks.values().for_each(&mut add);
                }
            }
            "per-call" => {
                for tweak in tweaks {
                    receiver
                        .candidate_output_spks(tweak, &scan_key, &spend_points)
                        .expect("spks")
                        .iter()
                        .for_each(&mut add);
                }
            }
            "batch" => {
                for chunk in tweaks.chunks(CHUNK) {
                    receiver
                        .candidate_output_spks_batch(chunk, &scan_key, &spend_points)
                        .expect("spks")
                        .iter()
                        .for_each(&mut add);
                }
            }
            other => panic!("unknown mode {other}"),
        }
        sum
    };

    // Warm the caches and the clock up.
    blocks.iter().take(blocks.len() / 8).for_each(|block| {
        std::hint::black_box(scan_block(block));
    });
    let mut total = 0;
    for _ in 0..passes {
        let next = AtomicUsize::new(0);
        let sum = AtomicU64::new(0);
        let start = Instant::now();
        thread::scope(|s| {
            for _ in 0..threads {
                s.spawn(|| {
                    while let Some(block) = blocks.get(next.fetch_add(1, Ordering::Relaxed)) {
                        sum.fetch_add(scan_block(block), Ordering::Relaxed);
                    }
                });
            }
        });
        print!("{:.1} ", start.elapsed().as_nanos() as f64 / n as f64);
        total = sum.into_inner();
    }
    println!("{total:016x}");
}
