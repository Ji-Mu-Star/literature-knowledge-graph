# Evidence graph: synthetic-two-paper-evidence-v1

Synthetic example: true
Status: partial

## Nodes

- **AdaExample** `E0001` (researcher); sources: S1; aliases: none
  - S1 / s1p1: “Researcher AdaExample introduces the method AlphaScan for the task FoamSorting.”
- **AlphaScan** `E0002` (method); sources: S1; aliases: AS
  - S1 / s1p1: “Researcher AdaExample introduces the method AlphaScan for the task FoamSorting.”
- **FoamSorting** `E0003` (task); sources: S1; aliases: none
  - S1 / s1p1: “Researcher AdaExample introduces the method AlphaScan for the task FoamSorting.”
- **BlueFoam** `E0004` (material); sources: S1; aliases: BF
  - S1 / s1p2: “The material BlueFoam (BF) is studied.”
- **PurityScore** `E0005` (metric); sources: S1; aliases: none
  - S1 / s1p2: “AlphaScan measures the metric PurityScore on BlueFoam.”
- **BaseScan** `E0006` (method); sources: S1; aliases: none
  - S1 / s1p3: “The baseline method BaseScan is used only as a comparator.”
- **StableSorting** `E0007` (conclusion); sources: S1; aliases: none
  - S1 / s1p4: “We conclude that AlphaScan supports the conclusion StableSorting for FoamSorting.”
- **BeaExample** `E0008` (researcher); sources: S2; aliases: none
  - S2 / s2p1: “Researcher BeaExample evaluates the method AlphaScan, also called AS, for the task FoamSorting.”
- **BlueFoam** `E0009` (material); sources: S2; aliases: BF
  - S2 / s2p1: “The material BlueFoam (BF) is evaluated.”
- **AlphaScan** `E0010` (method); sources: S2; aliases: AS
  - S2 / s2p1: “Researcher BeaExample evaluates the method AlphaScan, also called AS, for the task FoamSorting.”
- **FoamSorting** `E0011` (task); sources: S2; aliases: none
  - S2 / s2p1: “Researcher BeaExample evaluates the method AlphaScan, also called AS, for the task FoamSorting.”
- **PurityScore** `E0012` (metric); sources: S2; aliases: none
  - S2 / s2p2: “Under humid conditions, AlphaScan measures the metric PurityScore on BlueFoam.”
- **BaseScan** `E0013` (method); sources: S2; aliases: none
  - S2 / s2p3: “The baseline method BaseScan is used only as a comparator.”
- **StableSorting** `E0014` (conclusion); sources: S2; aliases: none
  - S2 / s2p4: “In this fabricated scenario, AlphaScan contradicts the conclusion StableSorting for FoamSorting.”

## Edges

- `R0001` **uses** `E0002` → `E0004`; condition: not stated; outcome: not stated
  - S1 / s1p2: “AlphaScan uses BlueFoam.”
- `R0002` **measures** `E0002` → `E0005`; condition: not stated; outcome: not stated
  - S1 / s1p2: “AlphaScan measures the metric PurityScore on BlueFoam.”
- `R0003` **compares** `E0002` → `E0006`; condition: not stated; outcome: not stated
  - S1 / s1p3: “AlphaScan compares BaseScan on PurityScore.”
- `R0004` **outperforms** `E0002` → `E0006`; condition: Under dry conditions; outcome: 92
  - S1 / s1p3: “Under dry conditions, AlphaScan outperforms BaseScan on PurityScore with a score of 92.”
- `R0005` **achieves** `E0002` → `E0005`; condition: Under dry conditions; outcome: 92
  - S1 / s1p4: “Under dry conditions, AlphaScan achieves 92 on PurityScore.”
- `R0006` **supports** `E0002` → `E0007`; condition: not stated; outcome: not stated
  - S1 / s1p4: “We conclude that AlphaScan supports the conclusion StableSorting for FoamSorting.”
- `R0007` **uses** `E0010` → `E0009`; condition: not stated; outcome: not stated
  - S2 / s2p2: “AlphaScan uses BlueFoam.”
- `R0008` **measures** `E0010` → `E0012`; condition: Under humid conditions; outcome: not stated
  - S2 / s2p2: “Under humid conditions, AlphaScan measures the metric PurityScore on BlueFoam.”
- `R0009` **compares** `E0010` → `E0013`; condition: not stated; outcome: not stated
  - S2 / s2p3: “AlphaScan compares BaseScan on PurityScore.”
- `R0010` **outperforms** `E0010` → `E0013`; condition: Under humid conditions; outcome: 84
  - S2 / s2p3: “Under humid conditions, AlphaScan outperforms BaseScan on PurityScore with a score of 84.”
- `R0011` **achieves** `E0010` → `E0012`; condition: Under humid conditions; outcome: 84
  - S2 / s2p4: “Under humid conditions, AlphaScan achieves 84 on PurityScore.”
- `R0012` **contradicts** `E0010` → `E0014`; condition: not stated; outcome: not stated
  - S2 / s2p4: “In this fabricated scenario, AlphaScan contradicts the conclusion StableSorting for FoamSorting.”
- `SC0001` **same_concept** `E0002` → `E0010`; condition: not stated; outcome: not stated
  - S1 / s1p4: “We conclude that AlphaScan supports the conclusion StableSorting for FoamSorting.”
  - S2 / s2p4: “In this fabricated scenario, AlphaScan contradicts the conclusion StableSorting for FoamSorting.”
- `SC0002` **same_concept** `E0003` → `E0011`; condition: not stated; outcome: not stated
  - S1 / s1p4: “We conclude that AlphaScan supports the conclusion StableSorting for FoamSorting.”
  - S2 / s2p4: “In this fabricated scenario, AlphaScan contradicts the conclusion StableSorting for FoamSorting.”
- `SC0003` **same_concept** `E0004` → `E0009`; condition: not stated; outcome: not stated
  - S1 / s1p4: “We conclude that AlphaScan supports the conclusion StableSorting for FoamSorting.”
  - S2 / s2p4: “In this fabricated scenario, AlphaScan contradicts the conclusion StableSorting for FoamSorting.”
- `SC0004` **same_concept** `E0005` → `E0012`; condition: not stated; outcome: not stated
  - S1 / s1p4: “We conclude that AlphaScan supports the conclusion StableSorting for FoamSorting.”
  - S2 / s2p4: “In this fabricated scenario, AlphaScan contradicts the conclusion StableSorting for FoamSorting.”
- `SC0005` **same_concept** `E0006` → `E0013`; condition: not stated; outcome: not stated
  - S1 / s1p4: “We conclude that AlphaScan supports the conclusion StableSorting for FoamSorting.”
  - S2 / s2p4: “In this fabricated scenario, AlphaScan contradicts the conclusion StableSorting for FoamSorting.”
- `SC0006` **same_concept** `E0007` → `E0014`; condition: not stated; outcome: not stated
  - S1 / s1p4: “We conclude that AlphaScan supports the conclusion StableSorting for FoamSorting.”
  - S2 / s2p4: “In this fabricated scenario, AlphaScan contradicts the conclusion StableSorting for FoamSorting.”

## Alignment and merge log

- `E0007` kept_separate `E0014`; basis: S1 / s1p4; reason: Cross-source terminology match is not instance identity.
- `E0002` kept_separate `E0010`; basis: S1 / s1p1; reason: Cross-source terminology match is not instance identity.
- `E0003` kept_separate `E0011`; basis: S1 / s1p1; reason: Cross-source terminology match is not instance identity.
- `E0005` kept_separate `E0012`; basis: S1 / s1p2; reason: Cross-source terminology match is not instance identity.
- `E0004` kept_separate `E0009`; basis: S1 / s1p2; reason: Cross-source terminology match is not instance identity.
- `E0006` kept_separate `E0013`; basis: S1 / s1p3; reason: Cross-source terminology match is not instance identity.

## Conflicts

- `C0001`: supports and contradicts relations occur for the same normalized concept pair (not adjudicated)
