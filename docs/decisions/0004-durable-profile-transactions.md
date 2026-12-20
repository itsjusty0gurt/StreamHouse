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

### Pass 3C implementation

The opt-in protected reservation uses journal v2 and the
`profile-protected-pairs-v1` reader capability. The only protected targets
are the OBS password and Soundboard relay key, each with its registered
configuration partner. A prior credential is represented by a digest, never
an old secret image. Replacement carries only DPAPI ciphertext; a null image
explicitly deletes the credential and its inventory entry. The existing
manifest anchor controls both worker publication and cold replay. Portable
Restore and transfer use JSON-only reservations.

The opt-in Counter retirement journal v3 uses reader capability
`profile-counter-retirement-v1`. Its only extra mutable paths are the
retired Counter's adjacent backup and a transaction-ID-keyed local recovery
record. Both value images and the definition are validated before anchoring.
Publication writes the recovery record first. Retired files are no longer
active inventory; reusing a Counter ID cannot displace its recovery record.
Viewer erasure is applied to these records as well as ordinary backups.

Bound publication is limited to the worker that reserved the transaction and
holds the publication gate. Other guarded readers may only see a complete
generation. If replay fails after the decision, further guarded reads fail
until a cold restart. The worker returns verified models and matching permits
for the GUI to install together. Normal close defers until the worker finishes;
direct event-loop exit drains it before Core unlocks the profile. Restore
reserves after services and preferences finish shutting down, then applies
only during next startup. Portable routine transfer publishes its new group,
routine, and provider links together. Viewer Merge uses the same coordinator
for its management and membership projections; the GUI merges live
observations onto the target rather than installing older projected records.
