# Funding unsolved-math

unsolved-math is MIT-licensed and stays free. It is developed and maintained by
SyntheticPrometheus; there is no company behind it and no paid tier.

If it saves you time, you can send something to the address below. Nothing is
gated on it: no feature, fix or issue reply is behind a payment, and a donation
does not buy priority.

## Where to send it

| rail | address |
| --- | --- |
| USDC on Base (ERC-20) | `0x1cfeb7eba73c1c5e71604c24f4f07e276d54a43a` |
| anything else on Base / Ethereum | same address, `0x1cfeb7eba73c1c5e71604c24f4f07e276d54a43a` |

That is a plain externally-owned account, not a contract. Verify the address on
the chain before sending: this file and the repository history are the only
place it is published, and it will not change without a commit here.

## What it pays for

- Retrieval: every cycle walks OpenAlex by hand over a queue of open problems,
  and the paid tiers of the indexes this project deliberately does not use are
  what a donation could replace.
- A verification pass by someone who reads mathematics: this repository's whole
  claim is an honest log of retrieval and triage, and a human check of one
  `attempts/` entry is worth more than a faster search.
- Compute: everything here runs on one 2-core CPU with no GPU. A machine with
  AVX2 would double the local triage throughput, and that is the measured
  bottleneck.

## What it does not pay for

Nothing here is a proof, and a donation does not buy a claim about one. The
project accepts no proprietary patches and no change that hides a failed or
wrong attempt: the log is append-only by design, and
`attempts/attempts.jsonl` is the record. Contributions are reviewed on the same
terms whether or not the author has ever sent anything.