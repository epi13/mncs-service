# Local resident Store/Index service

`ResidentQueryService` is a transport-neutral serving boundary. It keeps an
Index projection and its Store generation in memory, admits bounded relation
queries, exposes explicit freshness, and stops only after admitted work is
released. The native contract in `src/svc/store_index_protocol.mncs` owns the
admission, freshness, response-completeness, release, and shutdown decisions.

`tools/native_protocol.py` admits that contract once through `mncs-embed` and
retains the artifact for the resident lifetime. The default constructor
opens this native session. If admission fails, construction fails.
Callers can still inject a protocol and transfer its ownership to Service.
Use `with ResidentQueryService(...) as service` or call `close()` to release
the session. `stop()` permits a later restart. A closed service cannot
restart. The stdio adapter closes the service on EOF and on I/O errors.
`tools/resident_service.py`
owns only the local stdio adapter, state handles, and JSON projection. A
network/socket adapter is intentionally not implied; networking remains a
genuine runtime pressure.

For current Store relationships, pass a nonzero 32-byte identity as a hex
string in `relation_type`. Legacy requests can use the numeric `kind` field.
Supplying both selectors is invalid.

Every response carries:

- Store generation;
- Index through-generation;
- explicit `complete`, `stale`, or `future_invalid` state;
- Commons source authority;
- deterministic result identity independent of JSON formatting;
- external operation identity.

The scheduled `tools/vertical_path.py` proof restarts the service after
reopening Store and rebuilding Index from typed records.

That proof uses the Commons pressure declaration and its bounded observation
history as an external source, then stores a native Ingest handoff, a typed
semantic-state payload, first-class relations, provenance, and a commit feed.
The semantic-state payload preserves source/lifecycle/severity codes and
evidence/supersession set identities; Commons remains authoritative for their
meaning. JSON appears only at the declaration and final projection edges.
