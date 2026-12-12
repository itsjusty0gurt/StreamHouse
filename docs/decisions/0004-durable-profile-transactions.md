# ADR-0004: Durable profile transactions

- Date: 2026-12-11
- Status: Accepted
- Related: [ADR 0002](0002-hub-profile-compatibility.md)

## Context

Pass 2 protects individual writes and archive creation. Its paired writes
and Restore use ordered file replacement with in-process compensation. A
process exit between replacements can leave a mixture those writers cannot
recover from on startup.

## Decision

The Hub profile manifest is the transaction authority. A prepared,
checksummed journal records exact before/after images, unchanged store
generations, the profile identity and the prior completed transaction.
Before touching live stores, Core atomically anchors the journal and adds
the required reader capability. Startup takes the canonical lock, checks
that capability, and recovers anchored work before binding live services.
An atomic completion receipt retires the anchor. A journal that is not
anchored, including any retained completed journal, cannot write anything.

Use the independent [3A–3D slices](../architecture/hub-profile-compatibility-proposal.md#pass-3-slices).
3A permits registered JSON primaries only on an unbound profile. Restore is
planned to apply at a controlled restart in 3C. Do not use legacy private
copies as runtime fallbacks or include protected credentials in portable archives.

## Rationale

An authoritative commit decision makes process interruption recoverable
without treating stale filesystem artifacts as permission to write. Keeping
the existing profile root and domain validators also avoids introducing a
parallel runtime, changing stable IDs, or weakening the Pass 2 guard.

## Alternatives considered

- **Continue in-process compensation:** no decision or before-image survives a process exit.
- **Replay any valid-looking journal on disk:** risks overwriting later edits with a stale plan.
- **Replace the entire active profile for every paired write:** would require changing how existing owners resolve storage and carry unrelated state into each small transaction.

## Consequences

After a committed interruption, Hub either completes the exact transaction
or remains blocked with the evidence intact. It never starts on a mixed
generation. Older manifest-aware readers refuse enrolled profiles. Recovery
does not protect against storage loss, a non-cooperating writer, or deliberate
rollback of both the manifest and journal. Power-loss durability requires
separate Windows storage qualification in 3D.

## Affected components

`products/hub/core/profile_transactions.py`, Hub startup and compatibility,
the profile lock and inventory, and the backup preflight. Runtime paired
writers, Restore publication, migration, and transfer are not routed through
the new coordinator in 3A.

## Validation status

3A has focused process-interruption, startup, compatibility, and byte-preservation
coverage. Combined regression, released-version migration, and packaged
qualification are later slices.
