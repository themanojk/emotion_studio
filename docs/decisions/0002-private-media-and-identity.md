# Private media and conservative identity

Use Google Cloud Storage (`voice-emotion`) through ADC for durable media; keep the native ML
pipeline and a disposable local cache. Persist object references, sign playback on demand, and
use immutable full-SHA object keys with conditional creation. No public ACLs or automatic deletion.

Retain project/tenant review boundaries. Serialize claims before YouTube downloads and protect
canonical IDs, normalized hashes, clip IDs and sequence numbers in the database. Preserve every
YouTube origin when exact decoded audio shares a source. Version the normalization profile;
preserve rate and channels to avoid losing evidence. Millisecond bounds determine YouTube clip
identity and extraction. Similarity and overlap do not justify deletion or replacement of reviews; a rebuild that cuts
nearly the same span again (overlap/union at least 0.8) keeps the existing clip instead of adding
a twin.

Imports are synchronous with transaction-held locks for this single-machine app. This favors
simple crash rollback and strong deduplication over import throughput. A future scale-out design
needs durable job claims/leases and a queue outbox. Chromaprint is deferred to a calibrated,
human-reviewed candidate search because short speech/laughter is outside its strongest use case.

See [setup, migration, limitations and validation](../media-storage.md).
