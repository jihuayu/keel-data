.{
    name: "sqlite",
    version: "0.1.0",
    fingerprint: 0x82ce9308470c1b85,
    kovar: "0.1.0",
    paths: ["kovar.mod", "build.kova", "sqlite.kova", "client.kova", "stmt.kova", "types.kova", "config.kova", "ffi.kova", "operations.kova", "pool.kova", "scan.kova", "native"],
    capabilities: [.ffi],
    // The glue probes SQLite at runtime and can report an unavailable backend.
    links_native: None,
}
