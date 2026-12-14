# Changelog

## Unreleased

### Playback telemetry

* Expose optional per-stream base and adaptive prefetch targets and last-mount cache budgets with clamp reasons. Existing throughput fields retain their MiB/s values; session badges convert to decimal Mbps. No streaming or eviction policy changes.

### Bug Fixes

* **cache:** detect LRU eviction shortfall when unprotected candidates cannot satisfy the byte deficit so prefetch writes under physical pressure are refused, and short-circuit zero-target eviction scans before locking the index.
* **vfs:** skip concurrently unlinked child entries across both `getattr` (`ENOENT`) and synchronized `readdir_reply` validation under `_tree_lock`.
* **stream:** interrupt a parallel prefetch batch when a foreground reservation lies outside its assigned chunks, draining unrelated speculative transfers and forcing a clean reconnect if the primary response was already read without advancing `current_read_position`.

* **stream:** apply each handle's configured connection timeout to primary and speculative HTTP requests, so reused mount-scoped clients do not retain an older setting; preserve existing handles and other transport timeouts.

* **realdebrid:** move per-file link correlation logs to TRACE; retain the per-torrent DEBUG summary to avoid flooding synchronous console logging during large pack polling.

* **stream:** keep parallel prefetch running when a foreground reader is already served by the cache but has not released its reservation.
* **stream:** resume background prefetch after the current forward batch satisfies an urgent read, without holding an HTTP permit while waiting.
* **stream:** bound each primary HTTP chunk attempt by the configured chunk wait timeout, even when partial fragments keep arriving.
* **stream:** apply the chunk wait timeout to speculative response bodies so a slow trickle cannot keep a prefetch worker occupied indefinitely.
* **telemetry:** report the stream's configured prefetch worker count before its first upstream response.

### Diagnostics

* **settings:** document that tracemalloc changes require a backend restart; saving the value alone does not stop an active tracer.

* **stream:** include effective prefetch workers and chunk wait timeout in each stream initialization trace to distinguish open-handle settings from later UI saves.

* **stream:** time a bounded provider read by item ID without exposing the saved link or refreshing it, honoring forced environment DSN overrides when no settings file exists.

## [1.53.0](https://github.com/S0lidByte/CineFlow/compare/v1.52.17...v1.53.0) (2026-12-14)


### Features

* **telemetry:** expose effective playback budgets ([bce9fae](https://github.com/S0lidByte/CineFlow/commit/bce9fae2cd483891feffa7850fd19927244dcdf2))

## [1.52.17](https://github.com/S0lidByte/CineFlow/compare/v1.52.16...v1.52.17) (2026-12-06)


### Bug Fixes

* **realdebrid,program:** share RD 250/min quota and drain EventManager before client close ([#424](https://github.com/S0lidByte/CineFlow/issues/424)) ([b39f61e](https://github.com/S0lidByte/CineFlow/commit/b39f61ee30dc32bb0af1fbf141e4378f24d7efd1))
* **realdebrid,request:** bound torrent probe bursts, pace 429 retries, and stabilize circuit breaker ([#422](https://github.com/S0lidByte/CineFlow/issues/422)) ([458dbdd](https://github.com/S0lidByte/CineFlow/commit/458dbdd06fe972556533d4e32cff944f4ebfa29d))

## [1.52.16](https://github.com/S0lidByte/CineFlow/compare/v1.52.15...v1.52.16) (2026-12-03)


### Bug Fixes

* **items:** address CodeRabbit review feedback on refresh paths and retry count ([#421](https://github.com/S0lidByte/CineFlow/issues/421)) ([2017fa2](https://github.com/S0lidByte/CineFlow/commit/2017fa29aff514232233ecebb5aea73273aa8ef6))
* **subtitles,vfs:** Batch B12 — OpenSubtitles VIP stub fallback, SubDL TV/ZIP/redaction/scoring, and VFS colon parsing ([#418](https://github.com/S0lidByte/CineFlow/issues/418)) ([1d9e267](https://github.com/S0lidByte/CineFlow/commit/1d9e267254c173b52ea75978b9197ff2164ade9d))
* **vfs,updaters,items:** Batch B13a — VFS sync tolerance, updater refresh gating/URLs, multi-episode naming, and stream reset dedup ([#420](https://github.com/S0lidByte/CineFlow/issues/420)) ([b28b3a2](https://github.com/S0lidByte/CineFlow/commit/b28b3a20e4cb7e5e989065b82959aef40fc34a9c))

## [1.52.15](https://github.com/S0lidByte/CineFlow/compare/v1.52.14...v1.52.15) (2026-12-03)


### Bug Fixes

* **b11:** address CodeRabbit PR [#414](https://github.com/S0lidByte/CineFlow/issues/414) review findings ([#416](https://github.com/S0lidByte/CineFlow/issues/416)) ([2d17270](https://github.com/S0lidByte/CineFlow/commit/2d17270a3aaab3e02c85539bba9e3910f5dfe956))
* **downloaders:** surface AllDebrid file errors, defer active RD polling, and apply manual overrides ([#414](https://github.com/S0lidByte/CineFlow/issues/414)) ([1b54fa7](https://github.com/S0lidByte/CineFlow/commit/1b54fa79507ef34e8ac54e995267e6c0b0e83ba7))

## [1.52.14](https://github.com/S0lidByte/CineFlow/compare/v1.52.13...v1.52.14) (2026-12-02)


### Bug Fixes

* **backend:** fix items count cache key collision and non-fatal TVDB startup ([#407](https://github.com/S0lidByte/CineFlow/issues/407)) ([9ee279c](https://github.com/S0lidByte/CineFlow/commit/9ee279c856f690bf7293fa968380283ee4812fea))
* **content:** harden Listrr, MDBList, Trakt, and Overseerr ingestion and ID deduplication ([#410](https://github.com/S0lidByte/CineFlow/issues/410)) ([66347e6](https://github.com/S0lidByte/CineFlow/commit/66347e6c2fe90a93348b9e31c3f41421a913f817))
* **db:** enforce partial unique IDs and isolate scrape session threads ([#412](https://github.com/S0lidByte/CineFlow/issues/412)) ([76ea0cc](https://github.com/S0lidByte/CineFlow/commit/76ea0ccdb52be86331003c3d072ba2edc4dc8a4b))
* **indexer:** route TMDB-only shows to TVDB and harden episode lookup ([#409](https://github.com/S0lidByte/CineFlow/issues/409)) ([c837ac5](https://github.com/S0lidByte/CineFlow/commit/c837ac506c066bc8b17080febcd98d520e0874cf))
* **scrapers:** propagate rate limits and validate only aired episodes in packs ([#411](https://github.com/S0lidByte/CineFlow/issues/411)) ([df768ae](https://github.com/S0lidByte/CineFlow/commit/df768ae7c2b89d892918d2d7fc262390ef5178ec))
* **tests:** make timeout monitor stress test deterministic and align formatters ([#413](https://github.com/S0lidByte/CineFlow/issues/413)) ([d7892a4](https://github.com/S0lidByte/CineFlow/commit/d7892a4a520894afd574bcb673bc3fb964aef97a))

## [1.52.13](https://github.com/S0lidByte/CineFlow/compare/v1.52.12...v1.52.13) (2026-12-02)


### Bug Fixes

* **downloader:** gate TV arc prefix to anime and reject sample-only movies ([#405](https://github.com/S0lidByte/CineFlow/issues/405)) ([dafb7c7](https://github.com/S0lidByte/CineFlow/commit/dafb7c7a75af8b2c9bf20e86af25b22dba808dfe))
* **downloader:** scope ANIME_SPECIALS_PATTERN away from movies and fix RD premium check ([#406](https://github.com/S0lidByte/CineFlow/issues/406)) ([79f5bd9](https://github.com/S0lidByte/CineFlow/commit/79f5bd9cd90afbb63c9aa1d1e568506c74883344))
* **scrape:** block substring alias bypass and enforce TV inner-file identity ([#404](https://github.com/S0lidByte/CineFlow/issues/404)) ([770be54](https://github.com/S0lidByte/CineFlow/commit/770be5439380057e199509fd9594ae3ae576ed98))
* **scrape:** preserve queued uncached RD transfers and fix cached container check ([#402](https://github.com/S0lidByte/CineFlow/issues/402)) ([08a6c4c](https://github.com/S0lidByte/CineFlow/commit/08a6c4ccc5acae4aa28f0c22228442099689abe1))

## [1.52.12](https://github.com/S0lidByte/CineFlow/compare/v1.52.11...v1.52.12) (2026-11-29)


### Bug Fixes

* **stream:** harden retry budget reset, mid-stream 503 recovery, and cache trim/fallback ([#400](https://github.com/S0lidByte/CineFlow/issues/400)) ([f4bdaf1](https://github.com/S0lidByte/CineFlow/commit/f4bdaf131cc32aeeadf3391571055c0953b84d63))

## [1.52.11](https://github.com/S0lidByte/CineFlow/compare/v1.52.10...v1.52.11) (2026-11-28)


### Bug Fixes

* **streaming:** resolve backward pending demand deadlock, hot-demotion lock contention, and Trio-loop stalls ([#398](https://github.com/S0lidByte/CineFlow/issues/398)) ([638b59d](https://github.com/S0lidByte/CineFlow/commit/638b59d2497a933676447488ae2c07f5e1679877))

## [1.52.10](https://github.com/S0lidByte/CineFlow/compare/v1.52.9...v1.52.10) (2026-11-27)


### Bug Fixes

* **stream:** harden cache demotion sharding, speculative timeouts, and span recovery ([#396](https://github.com/S0lidByte/CineFlow/issues/396)) ([b61a20d](https://github.com/S0lidByte/CineFlow/commit/b61a20d3e49ca92e8f829873675353b9836ea703))

## [1.52.9](https://github.com/S0lidByte/CineFlow/compare/v1.52.8...v1.52.9) (2026-11-26)


### Bug Fixes

* **stream:** scale multi-worker parallel prefetch and remove hot-cache shard contention ([#394](https://github.com/S0lidByte/CineFlow/issues/394)) ([e0af868](https://github.com/S0lidByte/CineFlow/commit/e0af868a6aeee72cfd184ef1451ee7fceabcf040))

## [1.52.8](https://github.com/S0lidByte/CineFlow/compare/v1.52.7...v1.52.8) (2026-11-25)


### Bug Fixes

* **stream:** tune FUSE sysfs readahead, fix cache warm cap, and unblock cache locks ([#392](https://github.com/S0lidByte/CineFlow/issues/392)) ([48fc3b8](https://github.com/S0lidByte/CineFlow/commit/48fc3b83ab850a73fa60a0b252d4c769cfafb477))

## [1.52.7](https://github.com/S0lidByte/CineFlow/compare/v1.52.6...v1.52.7) (2026-11-25)


### Bug Fixes

* **stream:** eliminate HTTP/2 single-TCP bottleneck, pre-warm cache RAM, and track upstream throughput ([#390](https://github.com/S0lidByte/CineFlow/issues/390)) ([83f697d](https://github.com/S0lidByte/CineFlow/commit/83f697db1888d182c881f1b834b580765ec7c181))

## [1.52.6](https://github.com/S0lidByte/CineFlow/compare/v1.52.5...v1.52.6) (2026-11-25)


### Bug Fixes

* **stream:** harden VFS readdir concurrency, LRU cache shortfall, and parallel prefetch recovery ([#388](https://github.com/S0lidByte/CineFlow/issues/388)) ([16d1e76](https://github.com/S0lidByte/CineFlow/commit/16d1e76feb6830588d158158e3085ba05d1e4fcd))

## [1.52.5](https://github.com/S0lidByte/CineFlow/compare/v1.52.4...v1.52.5) (2026-11-23)


### Bug Fixes

* **stream:** bound stalled chunk recovery and keep prefetch moving ([#386](https://github.com/S0lidByte/CineFlow/issues/386)) ([c11e613](https://github.com/S0lidByte/CineFlow/commit/c11e6132f2a3bbe6a383b557f39d66899db6b597))

## [1.52.3](https://github.com/S0lidByte/CineFlow/compare/v1.52.2...v1.52.3) (2026-11-22)


### Bug Fixes

* **stream:** preserve the first missing chunk on prefetch reconnect ([a6e23e1](https://github.com/S0lidByte/CineFlow/commit/a6e23e16800b8f1bfe2c395976cc2e6b7487667e))

## [1.52.2](https://github.com/S0lidByte/CineFlow/compare/v1.52.1...v1.52.2) (2026-11-22)


### Bug Fixes

* **stream:** fence proactive transient delivery and sweep stale entries to prevent prefetch stalls ([855da58](https://github.com/S0lidByte/CineFlow/commit/855da5889452534852d59b36cb870f72a0eb93a6))

## [1.52.1](https://github.com/S0lidByte/CineFlow/compare/v1.52.0...v1.52.1) (2026-11-21)


### Bug Fixes

* **stream:** expose on_put_latency property on Cache to eliminate static analysis private usage ([8a60e25](https://github.com/S0lidByte/CineFlow/commit/8a60e25b41f7a957ccefe57e4bcb075537e5efcb))
* **stream:** protect hot-tier prefetch from warm watermark pressure and retain transient chunk delivery ([6f1b0bf](https://github.com/S0lidByte/CineFlow/commit/6f1b0bf5171d944a552aa3a28ee226bd43141137))

## [1.52.0](https://github.com/S0lidByte/CineFlow/compare/v1.51.2...v1.52.0) (2026-11-21)


### Features

* **stream:** enforce HTTP/1.1 transport isolation for multi-worker prefetch and harden prefetch guidance ([593a244](https://github.com/S0lidByte/CineFlow/commit/593a244b8762885aa0730e2c63d030634a61c614))

## [1.51.2](https://github.com/S0lidByte/CineFlow/compare/v1.51.1...v1.51.2) (2026-11-20)


### Bug Fixes

* **stream:** restore dynamic forward cluster stride tolerance to eliminate demuxing false seeks and prefetch aborts ([8bdb5d6](https://github.com/S0lidByte/CineFlow/commit/8bdb5d6b367b2eeed4a18d09a984670f3612a275))


### Reverts

* **stream:** restore 5MB forward demuxer stride tolerance to preserve discrete chunk seek semantics ([59979fc](https://github.com/S0lidByte/CineFlow/commit/59979fc3dc11933225eaacd75a7a4ce36e96d035))

## [1.51.1](https://github.com/S0lidByte/CineFlow/compare/v1.51.0...v1.51.1) (2026-11-17)


### Bug Fixes

* **transfers:** ensure TV show state bubbling and unknown state handling during transfer ingestion ([ecc030a](https://github.com/S0lidByte/CineFlow/commit/ecc030a83134590062bb99e25ecc699a6c66abcd))

## [1.51.0](https://github.com/S0lidByte/CineFlow/compare/v1.50.7...v1.51.0) (2026-11-17)


### Features

* **activity:** support TV show season and episode attachment for Real-Debrid transfers ([23723a9](https://github.com/S0lidByte/CineFlow/commit/23723a903f601eff4765af23bca4afff5380e206))

## [1.50.7](https://github.com/S0lidByte/CineFlow/compare/v1.50.6...v1.50.7) (2026-11-16)


### Bug Fixes

* **scrape:** remediate uncached stream resolution and Real-Debrid cloud transfers ([f0ede3f](https://github.com/S0lidByte/CineFlow/commit/f0ede3f2e0a9fc3ec3933641ec780ead6680a156))

## [1.50.6](https://github.com/S0lidByte/CineFlow/compare/v1.50.5...v1.50.6) (2026-11-15)


### Bug Fixes

* **stream:** derive baseline bitrate and enforce prefetch floor for smaller files ([92f9703](https://github.com/S0lidByte/CineFlow/commit/92f97037b58d55406e9792a629f71ff17454a026))
* **stream:** eliminate false seek generation bumps during 4K MKV demuxer forward striding ([2edaef3](https://github.com/S0lidByte/CineFlow/commit/2edaef39e47210f5418c24e5b02b200669b35744))
* **stream:** preserve unknown bitrate fallback while enforcing prefetch floor for low bitrate streams ([b99b291](https://github.com/S0lidByte/CineFlow/commit/b99b2913154b01a2b975560316930a7f7ba37150))
* **stream:** tune forward cluster stride tolerance to 5MB for 4K MKV demuxing without suppressing discrete chunk seeks ([e7c6c9c](https://github.com/S0lidByte/CineFlow/commit/e7c6c9c9d7952754e5e732a48ebd97068c1df715))

## [1.50.5](https://github.com/S0lidByte/CineFlow/compare/v1.50.4...v1.50.5) (2026-11-14)


### Bug Fixes

* **stream:** eliminate unbounded prefetch loop in parallel prefetch workers ([5317102](https://github.com/S0lidByte/CineFlow/commit/53171022a33a1e76f1dcac3f9fb53b18c048442b))
* **stream:** implement continuous parallel prefetch replenishment to eliminate buffer edge stalls ([10495f8](https://github.com/S0lidByte/CineFlow/commit/10495f8350e8ec5205579e9cc4f09f6e8ce6b594))

## [1.50.4](https://github.com/S0lidByte/CineFlow/compare/v1.50.3...v1.50.4) (2026-11-14)


### Bug Fixes

* **stream:** implement in-memory FUSE chunk slice acceleration to eliminate disk re-read storms ([c367b2d](https://github.com/S0lidByte/CineFlow/commit/c367b2d57a465fab34ca6d3ebdf7dd9be1419f8a))

## [1.50.3](https://github.com/S0lidByte/CineFlow/compare/v1.50.2...v1.50.3) (2026-11-14)


### Bug Fixes

* **stream:** eliminate cache probe threadpool starvation, seek desync, and false general_scan buffering ([3f934f9](https://github.com/S0lidByte/CineFlow/commit/3f934f95e27f185d3b6a49953b716d43135c84bc))

## [1.50.2](https://github.com/S0lidByte/CineFlow/compare/v1.50.1...v1.50.2) (2026-11-14)


### Bug Fixes

* **updaters:** resolve connection refused error handling, lazy revalidation, and plexapi registration ([52b1203](https://github.com/S0lidByte/CineFlow/commit/52b12031e32f6a10f089c574677c4bc149cd93ca))


### Documentation

* **changelog:** record updaters connection resilience fix ([a93d65b](https://github.com/S0lidByte/CineFlow/commit/a93d65b6de7b203a97158f9fe7bf10f1a9c028bf))

## [Unreleased](https://github.com/S0lidByte/CineFlow/compare/v1.50.2...HEAD)

### Bug Fixes

* **stream:** implement continuous parallel prefetch replenishment and sequential playback refill bypass to prevent buffer starvation during active streaming
* **stream:** implement in-memory FUSE chunk slice acceleration (`_memory_chunks` 256 MiB LRU cache) and single-read full chunk caching to eliminate 128 KiB disk re-read storms and threadpool contention during high-bitrate media playback
* **stream:** eliminate cache probe threadpool starvation, lock contention in read planning, backward seek horizon desynchronization, and false general_scan classification during active playback
* **updaters:** resolve Connection Refused (Errno 111) stack trace dumping, add lazy revalidation for offline media servers during startup, register PlexAPI if watchlist is enabled, and normalize base URLs ([52b1203](https://github.com/S0lidByte/CineFlow/commit/52b12031))

## [1.50.1](https://github.com/S0lidByte/CineFlow/compare/v1.50.0...v1.50.1) (2026-11-13)


### Bug Fixes

* **stream:** prioritize settings over hardcoded prefetch limits and add backend restart endpoint ([3259200](https://github.com/S0lidByte/CineFlow/commit/3259200b8cc2a3b0e76e51594f7018ad151fa560))
* **stream:** resolve sustained playback buffering from container interleaving and false seeks ([fa9c52e](https://github.com/S0lidByte/CineFlow/commit/fa9c52e4469a3daefe0231148fa9f900e3ed2158))


### Documentation

* update VFS caching and prefetch settings guide and changelog ([ae041f0](https://github.com/S0lidByte/CineFlow/commit/ae041f0cfa3eaf4ec587fcafa4756b51c76b3140))

## [Unreleased](https://github.com/S0lidByte/CineFlow/compare/v1.50.0...HEAD)

### Features

* **system:** add authenticated `POST /api/v1/system/restart` and `POST /api/v1/settings/restart` endpoints with pytest-safe scheduler ([3259200](https://github.com/S0lidByte/CineFlow/commit/3259200b))

### Bug Fixes

* **stream:** resolve sustained playback rebuffering from container interleaving by tracking monotonic playhead in `AdaptivePrefetchManager`, recognizing active playback horizon in `_is_sequential_cache_playback`, restricting generation seek triggers to `body_read`, and preserving active cache leases
* **stream:** prioritize settings over hardcoded prefetch limits; dynamic `max_window_chunks` scaling for high-bitrate DoVi media and baseline bitrate derivation for unprobed files $\ge 1\text{ GB}$ ([3259200](https://github.com/S0lidByte/CineFlow/commit/3259200b))

## [1.50.0](https://github.com/S0lidByte/CineFlow/compare/v1.49.2...v1.50.0) (2026-11-13)


### Features

* **streaming:** add configurable target_buffer_seconds and min_safe_runway_seconds to prevent prefetch starvation ([4afce05](https://github.com/S0lidByte/CineFlow/commit/4afce05088e65a04e85ea11d1e8287174d05715b))


### Bug Fixes

* **tests:** align keep_cache FileInfo test with real pyfuse3 behavior on Linux ([4f76c6a](https://github.com/S0lidByte/CineFlow/commit/4f76c6acae682daf3f94d980116a53398c83905a))


### Performance Improvements

* **vfs:** implement FUSE kernel readahead tuning, nursery spawn gating, stream pointer caching, and keep_cache=True ([25f75c4](https://github.com/S0lidByte/CineFlow/commit/25f75c499e663a03fc1cf4fe4945381bee2a5d41))

## [1.49.2](https://github.com/S0lidByte/CineFlow/compare/v1.49.1...v1.49.2) (2026-11-12)


### Bug Fixes

* **scraper:** filter unrelated results from manual scrape ([a3dbdb8](https://github.com/S0lidByte/CineFlow/commit/a3dbdb8b95509eb924c0deb8df1d95209dd95019))

## [1.49.1](https://github.com/S0lidByte/CineFlow/compare/v1.49.0...v1.49.1) (2026-11-12)


### Bug Fixes

* adaptive prefetch and streaming cache improvements ([566de9b](https://github.com/S0lidByte/CineFlow/commit/566de9b8f4d0856f888ea1048e78c444bc1f324b))
* **realdebrid:** align transfer title parsing and remove unused helper ([275a057](https://github.com/S0lidByte/CineFlow/commit/275a05793236082f082a2925b2660a2274455a59))
* satisfy pinned pyright 1.1.400 for retry-after date parsing ([37cc397](https://github.com/S0lidByte/CineFlow/commit/37cc39742993785934647e6ca411a9422b636e85))
* satisfy pyright for retry-after date parsing ([751b193](https://github.com/S0lidByte/CineFlow/commit/751b193f7246d0edf85679073c82b7d84adc5942))
* satisfy pyright for retry-after date parsing ([65c51ee](https://github.com/S0lidByte/CineFlow/commit/65c51ee914edfd8870984ce977faf758f7fe26f3))
* satisfy pyright for retry-after date parsing ([61cc6c7](https://github.com/S0lidByte/CineFlow/commit/61cc6c73dc685a0a9f35173d3b95f7cf7ccf9ca2))
* **vfs:** cross-platform uid/gid fallback and sync console logging ([ab8fe63](https://github.com/S0lidByte/CineFlow/commit/ab8fe63f1170369dcf9473a78e51ab52be2a5b54))
* websocket manager, realdebrid transfers, locking, request utils, and secure routers; add broad audit fixes tests ([73b085a](https://github.com/S0lidByte/CineFlow/commit/73b085ae1e6504af99097abaae8142d0b0c44caf))

## [1.49.0](https://github.com/S0lidByte/CineFlow/compare/v1.48.1...v1.49.0) (2026-11-09)


### Features

* **realdebrid:** display normalized transfer titles ([#357](https://github.com/S0lidByte/CineFlow/issues/357)) ([4166c0a](https://github.com/S0lidByte/CineFlow/commit/4166c0a9762e1b89094fd30e97354f7d32d0c09f))

## [1.48.1](https://github.com/S0lidByte/CineFlow/compare/v1.48.0...v1.48.1) (2026-11-08)


### Bug Fixes

* **realdebid:** correct uncached submission provider selection and circuit-breaker handling ([610bafd](https://github.com/S0lidByte/CineFlow/commit/610bafdf15164cb608eb542a02e467881f044e5e))
* resolve pyright unknown variable types ([baff063](https://github.com/S0lidByte/CineFlow/commit/baff063c4e80a046df37613a8f08736143237e2b))

## [1.48.0](https://github.com/S0lidByte/CineFlow/compare/v1.47.0...v1.48.0) (2026-11-08)


### Features

* **realdebrid:** add transfer attachment to media items and streaming support ([134b2b8](https://github.com/S0lidByte/CineFlow/commit/134b2b8c0867a944ebf09c34d7b12cc16e753d6d))

## [1.47.0](https://github.com/S0lidByte/CineFlow/compare/v1.46.1...v1.47.0) (2026-11-07)


### Features

* **realdebrid:** add cloud transfer management and durable monitoring ([fc697b0](https://github.com/S0lidByte/CineFlow/commit/fc697b08e87a32507b3f4f3c2afbdd97a4d50c3e))

## [1.46.1](https://github.com/S0lidByte/CineFlow/compare/v1.46.0...v1.46.1) (2026-11-07)


### Performance Improvements

* **calendar:** eliminate n+1 queries and lazyload heavy relations ([3a4c9f4](https://github.com/S0lidByte/CineFlow/commit/3a4c9f47fc149bb8792f44130f2b3828cdac00f6))

## [1.46.0](https://github.com/S0lidByte/CineFlow/compare/v1.45.4...v1.46.0) (2026-11-07)


### Features

* **plex:** secure webhook contract and harden playback session telemetry ([2f1ddc0](https://github.com/S0lidByte/CineFlow/commit/2f1ddc061f07e7f089d930f0b10fe196e610c462))
* **settings:** redact sensitive credentials and preserve on save ([7445a11](https://github.com/S0lidByte/CineFlow/commit/7445a11ba16f3220cc0cfefcf045ef68c5d51ac7))


### Bug Fixes

* **core:** gate server readiness on initial vfs synchronization ([83616ab](https://github.com/S0lidByte/CineFlow/commit/83616abd5c62d634dc1af17b8adc7fe56ce92257))
* **downloader:** correct movie pack matching and provider failover ([0f75235](https://github.com/S0lidByte/CineFlow/commit/0f75235bbf713bbfbaa7b7258ff701f2ace49260))

## [1.45.4](https://github.com/S0lidByte/CineFlow/compare/v1.45.3...v1.45.4) (2026-11-06)


### Bug Fixes

* **ci:** add labeler configuration and checkout step ([be1789c](https://github.com/S0lidByte/CineFlow/commit/be1789c5a061022a64065fb2ff896b5c215ffa4b))
* **downloaders:** harden Real-Debrid circuit breaker recovery ([#348](https://github.com/S0lidByte/CineFlow/issues/348)) ([5e015ab](https://github.com/S0lidByte/CineFlow/commit/5e015abe5410dd6e130b1d69a4d9a5a3a4bc43f0))

## [1.45.3](https://github.com/S0lidByte/CineFlow/compare/v1.45.2...v1.45.3) (2026-10-24)


### Performance Improvements

* **cache:** reduce hot-tier admission stalls and batch eviction cleanup ([#338](https://github.com/S0lidByte/CineFlow/issues/338)) ([5e619e4](https://github.com/S0lidByte/CineFlow/commit/5e619e441f3bcb236237f9d29d6787ded4a69aa5))

## [1.45.2](https://github.com/S0lidByte/CineFlow/compare/v1.45.1...v1.45.2) (2026-10-17)


### Bug Fixes

* **streaming:** harden VFS teardown and cache integrity (D60) ([#336](https://github.com/S0lidByte/CineFlow/issues/336)) ([5cc0daf](https://github.com/S0lidByte/CineFlow/commit/5cc0daf2629c96d8ad845fad16e763203a9ad0f3))

## [1.45.1](https://github.com/S0lidByte/CineFlow/compare/v1.45.0...v1.45.1) (2026-10-14)


### Bug Fixes

* **vfs:** atomic full synchronization and existing maintenance hardening ([#334](https://github.com/S0lidByte/CineFlow/issues/334)) ([ec93967](https://github.com/S0lidByte/CineFlow/commit/ec93967e8cef4fabbc008214d5b65844cf340744))

## [1.45.0](https://github.com/S0lidByte/CineFlow/compare/v1.44.4...v1.45.0) (2026-10-12)


### Features

* **settings,plex:** global blacklist clear maintenance action & plex token hardening ([#325](https://github.com/S0lidByte/CineFlow/issues/325)) ([a493945](https://github.com/S0lidByte/CineFlow/commit/a49394550e83b26884c95f6069135069b5437fcc))

## [1.44.4](https://github.com/S0lidByte/CineFlow/compare/v1.44.3...v1.44.4) (2026-10-12)


### Bug Fixes

* **streaming:** prevent false response-body stalls ([#323](https://github.com/S0lidByte/CineFlow/issues/323)) ([3cdbc18](https://github.com/S0lidByte/CineFlow/commit/3cdbc181c6027ba5a97081e7a3141b30a6843cb8))

## [1.44.3](https://github.com/S0lidByte/CineFlow/compare/v1.44.2...v1.44.3) (2026-10-12)


### Bug Fixes

* **streams:** isolate episode stream blacklist reset with candidate re-evaluation and parent protection ([#321](https://github.com/S0lidByte/CineFlow/issues/321)) ([f86024d](https://github.com/S0lidByte/CineFlow/commit/f86024d417ad262634e833f826fcc4b732a3cfe0))

## [1.44.2](https://github.com/S0lidByte/CineFlow/compare/v1.44.1...v1.44.2) (2026-10-11)


### Bug Fixes

* **items:** non-destructive stream unblacklist and candidate re-evaluation on reset ([#319](https://github.com/S0lidByte/CineFlow/issues/319)) ([007ddda](https://github.com/S0lidByte/CineFlow/commit/007dddab4045fd65620f8618af5488116b5e8e19))

## [1.44.1](https://github.com/S0lidByte/CineFlow/compare/v1.44.0...v1.44.1) (2026-10-11)


### Bug Fixes

* preserve streaming bitrate estimates and enforce RTN fetch restrictions ([#317](https://github.com/S0lidByte/CineFlow/issues/317)) ([151dc24](https://github.com/S0lidByte/CineFlow/commit/151dc24a918f73ecc77776fd7c48ea88e9e35447))

## [1.44.0](https://github.com/S0lidByte/CineFlow/compare/v1.43.2...v1.44.0) (2026-10-09)


### Features

* **vfs:** enhance streaming cache durability, transport recovery, and downloader deadlines ([45b905f](https://github.com/S0lidByte/CineFlow/commit/45b905fa2767217109c74708db209c1f153c1ce1))

## [1.43.2](https://github.com/S0lidByte/CineFlow/compare/v1.43.1...v1.43.2) (2026-10-06)


### Bug Fixes

* **streaming:** preserve playback priority under Plex analysis ([97ce47d](https://github.com/S0lidByte/CineFlow/commit/97ce47d06f00a717fd39f54c5b8e6028e24436e2))

## [1.43.1](https://github.com/S0lidByte/CineFlow/compare/v1.43.0...v1.43.1) (2026-10-06)


### Bug Fixes

* **streaming:** protect foreground playback runway against background admission contention ([f072e40](https://github.com/S0lidByte/CineFlow/commit/f072e405cf4006449c05e588faa14bc13681c3cc))

## [1.43.0](https://github.com/S0lidByte/CineFlow/compare/v1.42.5...v1.43.0) (2026-10-06)


### Features

* **streaming:** implement D80 runtime profile, cache autotune, and delivery pipeline ([01da91e](https://github.com/S0lidByte/CineFlow/commit/01da91ec7fd65e45fc884f2cf91a060a3ec7ffb1))


### Bug Fixes

* **vfs:** isolate read concurrency and prevent updater runaway loop (D79) ([810162a](https://github.com/S0lidByte/CineFlow/commit/810162ad9f1e7cac52ff5280678f89fc3d7f1fc0))

## [1.42.5](https://github.com/S0lidByte/CineFlow/compare/v1.42.4...v1.42.5) (2026-10-02)


### Bug Fixes

* **streaming:** preserve active cache headers and prevent recursive trim scan (D78) ([440b089](https://github.com/S0lidByte/CineFlow/commit/440b089bdb595fb511b29388a8dd141e874d252e))

## [1.42.4](https://github.com/S0lidByte/CineFlow/compare/v1.42.3...v1.42.4) (2026-09-30)


### Bug Fixes

* **vfs:** ensure close idempotency and isolate trio tokens against GC repeat teardown (D77-PRE) ([cf21c3f](https://github.com/S0lidByte/CineFlow/commit/cf21c3fe0de4fe57e381588d619d294366e4590f))

## [1.42.3](https://github.com/S0lidByte/CineFlow/compare/v1.42.2...v1.42.3) (2026-09-30)


### Bug Fixes

* **vfs:** harden VFS lifecycle teardown and reconfiguration (D76) ([eeb6364](https://github.com/S0lidByte/CineFlow/commit/eeb6364509b70a19441644bdb7b8d5439c986f94))

## [1.42.2](https://github.com/S0lidByte/CineFlow/compare/v1.42.1...v1.42.2) (2026-09-29)


### Bug Fixes

* **vfs:** fence MediaStream and cache lease lifecycle to FUSE file handle (D75) ([a20305c](https://github.com/S0lidByte/CineFlow/commit/a20305c01dcadba0fd66bf0989c40cd10fe66515))

## [1.42.1](https://github.com/S0lidByte/CineFlow/compare/v1.42.0...v1.42.1) (2026-09-29)


### Bug Fixes

* **vfs:** remediate D74 streaming cache eviction, prefetch horizon, and disk probe lookup ([967dfa6](https://github.com/S0lidByte/CineFlow/commit/967dfa6f9e2522e816d92944b2a3d9bab1a11c87))

## [1.42.0](https://github.com/S0lidByte/CineFlow/compare/v1.41.3...v1.42.0) (2026-09-29)


### Features

* **vfs:** implement D74 active stream lease protection and safe cache eviction ([1e61c88](https://github.com/S0lidByte/CineFlow/commit/1e61c88378c4595d3dba8356b36662f3a97290b3))


### Bug Fixes

* **vfs:** add eviction_refusal_counter and is_chunk_lease_protected aliases on Cache ([8b7ac83](https://github.com/S0lidByte/CineFlow/commit/8b7ac8379d024b60a205565f142ef70daefe91f8))

## [1.41.3](https://github.com/S0lidByte/CineFlow/compare/v1.41.2...v1.41.3) (2026-09-28)


### Bug Fixes

* **ranking:** remediate QxR/retags false penalties and establish balanced default ranking ([ec17fdc](https://github.com/S0lidByte/CineFlow/commit/ec17fdc6c24b51bd15cf868cf7e240a397644f72))

## [1.41.2](https://github.com/S0lidByte/CineFlow/compare/v1.41.1...v1.41.2) (2026-09-28)


### Bug Fixes

* **security:** re-rotate credentials and sanitize local VFS freeze documentation ([4e8416e](https://github.com/S0lidByte/CineFlow/commit/4e8416e0650e540b01f2509118528d2bfdbec381))
* **vfs:** remediate HTTP range RFC 9110 parsing, harden cache eviction, and rotate credentials ([4281f70](https://github.com/S0lidByte/CineFlow/commit/4281f708f00470301d99bc9f50c67ebc8149cc47))

## [1.41.1](https://github.com/S0lidByte/CineFlow/compare/v1.41.0...v1.41.1) (2026-09-27)


### Bug Fixes

* **docker:** bind frontend to 127.0.0.1:3000 to prevent WSL2 IPv6 relay hang ([155b776](https://github.com/S0lidByte/CineFlow/commit/155b7765eebe93866056e0740b930f855dcdc06e))
* **indexers:** handle placeholder Trakt client ID and cache show aliases ([2097518](https://github.com/S0lidByte/CineFlow/commit/2097518beb259016d6bf5dcdbf3ebd71cc932592))
* **trakt:** support unified client ID resolution and read-only token schema ([e0d0b73](https://github.com/S0lidByte/CineFlow/commit/e0d0b7344f23b9c94b8fd842a5403979aaaa2bd6))
* **vfs:** align range refusal exception signature and enforce HTTP range integrity ([9ebd7c6](https://github.com/S0lidByte/CineFlow/commit/9ebd7c6222d600cca709730a370ca88a4fbcd35b))
* **vfs:** eliminate unnecessary None comparison on file_size for pyright ([fd6b6a1](https://github.com/S0lidByte/CineFlow/commit/fd6b6a13cc2bbdc1382010688dda16cc9b3a4528))

## [1.41.0](https://github.com/S0lidByte/CineFlow/compare/v1.40.0...v1.41.0) (2026-09-26)


### Features

* **media:** enrich parsed audio channels & support media quality matrix (AVAIL-001) ([16730e5](https://github.com/S0lidByte/CineFlow/commit/16730e591814f46c11e5d4a8728fc10ea504c6c1))
* **vfs:** certify adaptive prefetch and real-fuse streaming ([99fd2f7](https://github.com/S0lidByte/CineFlow/commit/99fd2f7f07a313347b5dbb512dbe18160c32b54a))

## [1.40.0](https://github.com/S0lidByte/CineFlow/compare/v1.39.0...v1.40.0) (2026-09-26)


### Features

* **trash:** complete TRASH-001 evidence closure ([85504f2](https://github.com/S0lidByte/CineFlow/commit/85504f290947a7ff678d296e14a2100043164505))


### Bug Fixes

* **test-stack:** configure RFC-compliant network alias for zilean-db in stack-test compose ([6bd0a45](https://github.com/S0lidByte/CineFlow/commit/6bd0a45376695cfd67c35ce014716a4afb84395b))

## [1.39.0](https://github.com/S0lidByte/CineFlow/compare/v1.38.0...v1.39.0) (2026-09-25)


### Features

* **ecosystem:** plex stream session attribution and TRaSH guides custom formats scoring (ECO-001, ECO-002) ([0319367](https://github.com/S0lidByte/CineFlow/commit/031936726b287a253d646333077d4ad2cd42ce15))
* **rebrand:** container defaults and entrypoint interpreter precedence (REBRAND-003) ([8688f3d](https://github.com/S0lidByte/CineFlow/commit/8688f3d48c238fbc8d389310b50494a2dcb60eca))


### Documentation

* **rebrand:** documentation, migration guides & API reference audit (REBRAND-004) ([3105994](https://github.com/S0lidByte/CineFlow/commit/3105994989feab9a0167984755eee79bd3aa01ec))

## [1.38.0](https://github.com/S0lidByte/CineFlow/compare/v1.37.0...v1.38.0) (2026-09-23)


### Features

* **config:** support CINEFLOW_* environment variables and dual settings resolution (REBRAND-001) ([4b543b3](https://github.com/S0lidByte/CineFlow/commit/4b543b39615f5ee1fcffa4b74dc30ca5e2e18662))
* **items:** add deterministic keyset cursor pagination with backward compatibility ([eafdeec](https://github.com/S0lidByte/CineFlow/commit/eafdeecad4fa262c06665ebc7edfe465273c9752))


### Bug Fixes

* **scraping:** accept future broadcast years for multi-season TV series ([4e065aa](https://github.com/S0lidByte/CineFlow/commit/4e065aa6c057ddd9d396770fc42110fbadb356b4))

## [1.37.0](https://github.com/S0lidByte/CineFlow/compare/v1.36.2...v1.37.0) (2026-09-23)


### Features

* **telemetry:** implement in-memory playback telemetry collector, VFS lifecycle hooks, and REST/SSE endpoints ([1520db4](https://github.com/S0lidByte/CineFlow/commit/1520db458ecfa3a39ac633f21c6592f72bf0a09f))

## [1.36.2](https://github.com/S0lidByte/CineFlow/compare/v1.36.1...v1.36.2) (2026-09-22)


### Bug Fixes

* **scrape:** reset failed attempts and unpause state when auto-scraping requested seasons ([90976e6](https://github.com/S0lidByte/CineFlow/commit/90976e6b109005cb974c284021dd8ae1e18d15dc))

## [1.36.1](https://github.com/S0lidByte/CineFlow/compare/v1.36.0...v1.36.1) (2026-09-21)


### Bug Fixes

* **stream:** forward sanitized headers to ffmpeg and ffprobe for cdn streams ([13866f3](https://github.com/S0lidByte/CineFlow/commit/13866f3c1af91486dfea8ad7956c30c80116779a))

## [1.36.0](https://github.com/S0lidByte/CineFlow/compare/v1.35.0...v1.36.0) (2026-09-21)


### Features

* **scheduler:** outbox-powered periodic auto-retry dispatcher ([59bde07](https://github.com/S0lidByte/CineFlow/commit/59bde071a58df46c505c53bd674a9ed65615d63c))

## [1.35.0](https://github.com/S0lidByte/CineFlow/compare/v1.34.2...v1.35.0) (2026-09-18)


### Features

* **contracts:** implement provider protocols, outbox engine, and alldebrid v4.1 ([0d8c434](https://github.com/S0lidByte/CineFlow/commit/0d8c4346720e21d09689750bbfb0b784ef655ed8))


### Bug Fixes

* **scraping:** harden durable links and title matching ([9c7d8dd](https://github.com/S0lidByte/CineFlow/commit/9c7d8dd58089507fbc3617ec605ebdfb0ab12fda))

## [1.34.2](https://github.com/S0lidByte/CineFlow/compare/v1.34.1...v1.34.2) (2026-09-17)


### Bug Fixes

* **alembic:** resolve postgres downgrade type mismatch and repair idempotency ([32ae1f9](https://github.com/S0lidByte/CineFlow/commit/32ae1f9854008c22acf84f4376c6f50f874f0b4b))

## [1.34.1](https://github.com/S0lidByte/CineFlow/compare/v1.34.0...v1.34.1) (2026-09-16)


### Bug Fixes

* **logging:** harden redaction for SubDL and HTTPX and demote db micro-timing logs to trace ([ca659c3](https://github.com/S0lidByte/CineFlow/commit/ca659c3daf2b6be083142dd340ba7e602ce5df77))

## [1.34.0](https://github.com/S0lidByte/CineFlow/compare/v1.33.1...v1.34.0) (2026-09-16)


### Features

* **outbox:** implement OperationLedger durable dispatcher, timeline API, and metrics ([c385e7e](https://github.com/S0lidByte/CineFlow/commit/c385e7e1aee95b44fb02d2eddb6251f64d740d81))

## [1.33.1](https://github.com/S0lidByte/CineFlow/compare/v1.33.0...v1.33.1) (2026-09-10)


### Bug Fixes

* **lint:** organize imports and clean up types in request utility and scrape router ([07faf8f](https://github.com/S0lidByte/CineFlow/commit/07faf8f2eacf65020f112e2261635e725cf04ef1))
* **pipeline:** cascade pause and unpause across hierarchy and enable requeue of paused items ([d5d668f](https://github.com/S0lidByte/CineFlow/commit/d5d668f49c94dba55c6d5be337dc604f79f168d1))
* **typing:** add pyright compatibility ignores for parsedate_to_datetime in request utility ([8234c29](https://github.com/S0lidByte/CineFlow/commit/8234c292193e40d3d991d76bee6e5845163f6713))

## [1.33.0](https://github.com/S0lidByte/CineFlow/compare/v1.32.0...v1.33.0) (2026-09-10)


### Features

* **contracts:** add normalized provider error taxonomy and contract test fixtures ([6f00ac8](https://github.com/S0lidByte/CineFlow/commit/6f00ac8dd1405aab8bb48cadd19ecadae8606613))


### Bug Fixes

* **contracts:** satisfy pyright strict typing in error normalization ([f564a66](https://github.com/S0lidByte/CineFlow/commit/f564a66836e86601200f19bae3332fa8645392fa))

## [1.32.0](https://github.com/S0lidByte/CineFlow/compare/v1.31.7...v1.32.0) (2026-09-10)


### Features

* **core:** add state matrix, provider error taxonomy, and headless openapi exporter ([d2cb0ac](https://github.com/S0lidByte/CineFlow/commit/d2cb0ac102d81ef03e8db986f21c4635b94ad954))


### Bug Fixes

* **ci:** isolate privileged integration tests ([1bf9f88](https://github.com/S0lidByte/CineFlow/commit/1bf9f88a9240bf648f1329bf5bddec58317d5c27))

## [1.31.7](https://github.com/S0lidByte/CineFlow/compare/v1.31.6...v1.31.7) (2026-09-10)


### Bug Fixes

* preserve pipeline state when resuming paused media ([9b307e0](https://github.com/S0lidByte/CineFlow/commit/9b307e022c888bf3a2bdd57c3c6836221a9ae64a))

## [1.31.6](https://github.com/S0lidByte/CineFlow/compare/v1.31.5...v1.31.6) (2026-09-09)


### Bug Fixes

* **scrapers:** harden RTN parsing, blacklist filtering, retry bounds, and prowlarr concurrency ([9a4a71f](https://github.com/S0lidByte/CineFlow/commit/9a4a71fcc1adfa826df79d1fb20b7e8920475a83))
* **scrapers:** safely access blacklisted_streams on item candidates ([954a745](https://github.com/S0lidByte/CineFlow/commit/954a745a7db3b3a047be315eb49ff8cc7a8247ad))
* **types:** resolve pyright diagnostics for item.parent and blacklisted_infohashes ([e21ce96](https://github.com/S0lidByte/CineFlow/commit/e21ce963d55b629e8f97a5d1938519da915a0c4e))

## [1.31.5](https://github.com/S0lidByte/CineFlow/compare/v1.31.4...v1.31.5) (2026-09-09)


### Bug Fixes

* **scrapers:** harden zilean direct-DMM integration and settings connectivity ([a83c230](https://github.com/S0lidByte/CineFlow/commit/a83c230f49d94936e607ff467510c779d8248e3a))

## [1.31.4](https://github.com/S0lidByte/CineFlow/compare/v1.31.3...v1.31.4) (2026-09-08)


### Bug Fixes

* **backend:** recursive AllDebrid folder extraction and synchronous cache init ([e0a839e](https://github.com/S0lidByte/CineFlow/commit/e0a839ebd8118b2bd386453e38e84b9c7b931945))

## [1.31.3](https://github.com/S0lidByte/CineFlow/compare/v1.31.2...v1.31.3) (2026-09-07)


### Bug Fixes

* **backend:** harden streaming cache, vfs teardown, updater workflows, and test coverage ([e121568](https://github.com/S0lidByte/CineFlow/commit/e121568eb6002f2907d82114f0c55967682f594f))

## [1.31.2](https://github.com/S0lidByte/CineFlow/compare/v1.31.1...v1.31.2) (2026-09-07)


### Bug Fixes

* **scrapers:** harden prowlarr session initialization, concurrency limits and thread-safe indexer pruning ([4e28c87](https://github.com/S0lidByte/CineFlow/commit/4e28c8744f8f6296d8394e5fccf0dbea0d825341))

## [1.31.1](https://github.com/S0lidByte/CineFlow/compare/v1.31.0...v1.31.1) (2026-09-07)


### Bug Fixes

* **pipeline:** classify transient debrid errors and fix child media item stream ownership ([9ca86cd](https://github.com/S0lidByte/CineFlow/commit/9ca86cd54e3a58217c7f713e2f05e0add7e56dea))

## [1.31.0](https://github.com/S0lidByte/CineFlow/compare/v1.30.0...v1.31.0) (2026-09-06)


### Features

* **items:** active-stream blacklisting lifecycle, VFS teardown & Plex trash cleanup ([748e88b](https://github.com/S0lidByte/CineFlow/commit/748e88b124e787d58d8a1cc5b6cd0249deac7f94))


### Bug Fixes

* **backend:** resolve release pyright checks ([2862850](https://github.com/S0lidByte/CineFlow/commit/2862850d10863ec76b4dab0ba42ef9c36e5ada58))
* **ci:** prevent verify regressions ([c32cad6](https://github.com/S0lidByte/CineFlow/commit/c32cad65634895e380008d729f67085890b254de))

## [1.30.0](https://github.com/S0lidByte/CineFlow/compare/v1.29.27...v1.30.0) (2026-09-06)


### Features

* **subtitles:** add anonymous and authenticated login unit tests for opensubtitles ([c4693b4](https://github.com/S0lidByte/CineFlow/commit/c4693b482de92d2e943919da99bfc70e5102c566))


### Bug Fixes

* **backend:** resolve pyright type narrowing and optional response findings ([ee8c278](https://github.com/S0lidByte/CineFlow/commit/ee8c27839423c3f1b38ccda5779da953b6d49aad))
* **scrapers:** enforce set-intersection language predicate and harden multi retry ([87a1865](https://github.com/S0lidByte/CineFlow/commit/87a18653d2d35711189e9036325931c17b717455))

## [1.29.27](https://github.com/S0lidByte/CineFlow/compare/v1.29.26...v1.29.27) (2026-09-02)


### Bug Fixes

* **vfs:** isolate Trio streaming pool and close FUSE lifecycle race ([c072992](https://github.com/S0lidByte/CineFlow/commit/c0729920aa519488105e1b833916d69608e7caf3))

## [1.29.26](https://github.com/S0lidByte/CineFlow/compare/v1.29.25...v1.29.26) (2026-08-28)


### Bug Fixes

* harden startup and HLS cleanup ([0f322df](https://github.com/S0lidByte/CineFlow/commit/0f322dfa99d9a28cca9fabb364e186a8994cf61a))

## [1.29.25](https://github.com/S0lidByte/CineFlow/compare/v1.29.24...v1.29.25) (2026-08-27)


### Bug Fixes

* annotate cachetools TTL caches ([459b3aa](https://github.com/S0lidByte/CineFlow/commit/459b3aa31cc819b8bf6aa7b8c53a9f8bc101aa15))

## [1.29.24](https://github.com/S0lidByte/CineFlow/compare/v1.29.23...v1.29.24) (2026-08-02)


### Bug Fixes

* **streaming:** restore reliable resume and prefetch ([84062f5](https://github.com/S0lidByte/CineFlow/commit/84062f515e0d1caebb1a90ed5769cdfda195ced4))

## [1.29.23](https://github.com/S0lidByte/CineFlow/compare/v1.29.22...v1.29.23) (2026-08-02)


### Bug Fixes

* **streaming:** make hybrid cache resume race-safe ([#240](https://github.com/S0lidByte/CineFlow/issues/240)) ([311d5c1](https://github.com/S0lidByte/CineFlow/commit/311d5c120463c4cd850aa59c445c6545728dbbb6))

## [1.29.22](https://github.com/S0lidByte/CineFlow/compare/v1.29.21...v1.29.22) (2026-08-02)


### Bug Fixes

* **streaming:** reconnect after empty prefetch responses ([f1128c1](https://github.com/S0lidByte/CineFlow/commit/f1128c11f72e1733ab82190f470b5894c87e0d58))

## [1.29.21](https://github.com/S0lidByte/CineFlow/compare/v1.29.20...v1.29.21) (2026-08-02)


### Bug Fixes

* **db:** add Postgres startup recovery error markers to transient error classification ([86cfabf](https://github.com/S0lidByte/CineFlow/commit/86cfabfd7a5ab879a4aead6795e47b8bd71e2f59))

## [1.29.20](https://github.com/S0lidByte/CineFlow/compare/v1.29.19...v1.29.20) (2026-08-02)


### Bug Fixes

* **stream:** restrict background stream worker initialization to body_read ([08c8143](https://github.com/S0lidByte/CineFlow/commit/08c814307e6832810e659846e9ebdf67d5c852fb))
* **stream:** restrict stream worker initialization in read_lifecycle to uncached body_read ([deede31](https://github.com/S0lidByte/CineFlow/commit/deede31cb0a5a580bd022bdb1390a65ea61f83dc))
* **stream:** update stream position in real-time and propagate EOF on socket to trigger automatic URL refresh ([34d028c](https://github.com/S0lidByte/CineFlow/commit/34d028ca1c2a6b2cf761dd0df4df686af96e7d62))

## [1.29.19](https://github.com/S0lidByte/CineFlow/compare/v1.29.18...v1.29.19) (2026-08-02)


### Bug Fixes

* **stream:** prevent concurrent nursery.start race condition in read_lifecycle ([595fe3e](https://github.com/S0lidByte/CineFlow/commit/595fe3e907ad395b896f28ff0ae12eafd7558e88))

## [1.29.18](https://github.com/S0lidByte/CineFlow/compare/v1.29.17...v1.29.18) (2026-08-02)


### Bug Fixes

* **stream:** treat prefetch EmptyDataException as non-fatal; fix retry counter reset ([d0b52fc](https://github.com/S0lidByte/CineFlow/commit/d0b52fcc60d02dd61cc3806864bdb9b98db8d7fb))

## [1.29.17](https://github.com/S0lidByte/CineFlow/compare/v1.29.16...v1.29.17) (2026-08-02)


### Bug Fixes

* **media-stream:** refresh debrid URL on empty-data response to break dead-loop on expired links ([03e61e8](https://github.com/S0lidByte/CineFlow/commit/03e61e8a4367553a53fd4d7879593e96d2036550))

## [1.29.16](https://github.com/S0lidByte/CineFlow/compare/v1.29.15...v1.29.16) (2026-08-02)


### Bug Fixes

* **media-stream:** fix gap_range pyright type issue for contiguous prefetch gap ([535296e](https://github.com/S0lidByte/CineFlow/commit/535296e1fbb28d3d178bca3604d24c93e023289e))
* **media-stream:** position stream worker at first uncached chunk on cache_hit and read small gaps contiguous ([1fda618](https://github.com/S0lidByte/CineFlow/commit/1fda618833aedf347d70ac73e6d9abbddc768afc))

## [1.29.15](https://github.com/S0lidByte/CineFlow/compare/v1.29.14...v1.29.15) (2026-08-01)


### Bug Fixes

* **media-stream:** accumulate partial raw socket reads up to chunk size to prevent stream corruption ([d32ca25](https://github.com/S0lidByte/CineFlow/commit/d32ca2594441515792ea3c2fe0a6dfae044293cc))

## [1.29.14](https://github.com/S0lidByte/CineFlow/compare/v1.29.13...v1.29.14) (2026-08-01)


### Bug Fixes

* **media-stream:** remove general_scan from starting self.run to eliminate duplicate HTTP connections during discrete scans ([4f100b4](https://github.com/S0lidByte/CineFlow/commit/4f100b48390c61bd672de7a01474ac8b0bc0ce62))

## [1.29.13](https://github.com/S0lidByte/CineFlow/compare/v1.29.12...v1.29.13) (2026-08-01)


### Bug Fixes

* **ffprobe:** annotate dict_data as dict[str, Any] in _normalize_stream_codec_types for Pyright compliance ([1ead91c](https://github.com/S0lidByte/CineFlow/commit/1ead91c6a01c23c127adb325597f2d3f58de7797))
* **ffprobe:** full audit fixes — discriminator fallback, return type, exception chain, default_factory, sample_rate, fps guard, filename preference ([ad24852](https://github.com/S0lidByte/CineFlow/commit/ad248522abea41f971a47bf84e7c8675c3bc1bf2))
* **ffprobe:** resolve 5 Pyright type errors by using default=[] and explicit list type guards ([e76870a](https://github.com/S0lidByte/CineFlow/commit/e76870a4320f27cacc407585de9350f5dc9ef471))
* **ffprobe:** return dict_data in _normalize_stream_codec_types for 100% Pyright compliance ([46af85e](https://github.com/S0lidByte/CineFlow/commit/46af85e711026e5cd83cc97678a4d491dccd53f1))
* **ffprobe:** use typing.cast in _normalize_stream_codec_types for 100% Pyright type safety ([3ae9211](https://github.com/S0lidByte/CineFlow/commit/3ae921124420f716907de772000dc00e160153f1))

## [1.29.12](https://github.com/S0lidByte/CineFlow/compare/v1.29.11...v1.29.12) (2026-08-01)


### Bug Fixes

* **media-analysis:** add fallback wildcard case to match stream statement for Pyright exhaustiveness ([b11c3be](https://github.com/S0lidByte/CineFlow/commit/b11c3be15be9d2d71df02901cb09a3ccb9d7cd1b))
* **media-analysis:** clean up FFProbeResponse streams type annotation for 100% Pyright CI compliance ([3e82f7f](https://github.com/S0lidByte/CineFlow/commit/3e82f7f0f0aef6bfbf878c4dce42bd465c24eed9))
* **media-analysis:** eliminate Pyright type warnings and resolve ffprobe stream discriminator validation ([dccb3ff](https://github.com/S0lidByte/CineFlow/commit/dccb3ff4ef3e21ce7340e20af1d3a28198535707))
* **media-analysis:** pass discriminator directly to Field() to fix Pyright reportUnknownVariableType CI error ([078c021](https://github.com/S0lidByte/CineFlow/commit/078c0217587422f31b7f48ac358e1ef256b8a091))
* **media-analysis:** remove discriminator from Field() on list type to fix Pydantic schema generation ([5b5b79c](https://github.com/S0lidByte/CineFlow/commit/5b5b79c6c8b4886fe3e8712ca0e8f488f8c40f33))
* **media-analysis:** resolve FFProbeResponse Pydantic validation errors for missing tags and stream union discriminator ([86babe6](https://github.com/S0lidByte/CineFlow/commit/86babe6874c7ceb7cb8bc1e510f7555960ad2dfa))
* **media-analysis:** resolve FFProbeResponse Pydantic validation errors for missing tags and stream union discriminator ([7b1fa83](https://github.com/S0lidByte/CineFlow/commit/7b1fa83585684146ee768cc4d498ea7387a4d233))
* **media-analysis:** resolve Pyright type annotation and ffprobe stream Field discriminator ([88d9fda](https://github.com/S0lidByte/CineFlow/commit/88d9fda9b6922528cffd91b2c03ffcda4b323f4e))
* **media-analysis:** resolve Pyright type annotation and ffprobe stream Union discriminator ([e722890](https://github.com/S0lidByte/CineFlow/commit/e722890358eb0d0ad7f2db708a6ea833d587f7eb))
* **media-analysis:** type streams as list[Any] in FFProbeResponse for clean Pyright evaluation ([ee069fc](https://github.com/S0lidByte/CineFlow/commit/ee069fcb0d4dfef347966c22f2867905e54b28c8))
* **media-analysis:** use default=[] on streams Field to eliminate Pyright list[Unknown] CI warning ([28c31ca](https://github.com/S0lidByte/CineFlow/commit/28c31ca11f5833be84c2df4bd7975239f180c475))
* resolve PyFuse3 kernel inode lifecycle, read event drop, and cache demotion race conditions ([c791f7a](https://github.com/S0lidByte/CineFlow/commit/c791f7ab3e14c0db5a425efe06922a761bfa5ee3))
* restore ffprobe discriminated union streams, remove db.py dead comment, clean subdl unused params ([ca7f1a1](https://github.com/S0lidByte/CineFlow/commit/ca7f1a1ce234cdbe3d0ec2b3adbadf08c98503c6))

## [1.29.11](https://github.com/S0lidByte/CineFlow/compare/v1.29.10...v1.29.11) (2026-08-01)


### Bug Fixes

* resolve VFS media disappearance on restart by fixing false dead-link triggers during URL refresh and ensuring VFS tree populates on sync ([2313bff](https://github.com/S0lidByte/CineFlow/commit/2313bff8a23da58c2d92af80afb74dd0b20f51e0))

## [1.29.10](https://github.com/S0lidByte/CineFlow/compare/v1.29.9...v1.29.10) (2026-08-01)


### Bug Fixes

* **streaming:** include general_scan in event_values filter to fix Android ExoPlayer stream hang ([533f1d6](https://github.com/S0lidByte/CineFlow/commit/533f1d62db0efdc77d02e10867f3f1db36db385d))

## [1.29.9](https://github.com/S0lidByte/CineFlow/compare/v1.29.8...v1.29.9) (2026-08-01)


### Bug Fixes

* **event-manager:** safely access mutex for uninitialized EventManager instances ([1dd9213](https://github.com/S0lidByte/CineFlow/commit/1dd9213a269c466394ad680e994e2da86fd47634))
* resolve Trakt infinite pagination, Plex local ratingKey URL, scrapers ThreadPoolExecutor hang, RealDebrid fair usage intercept, ItemLock release, and cache demotion race ([5e5a2b0](https://github.com/S0lidByte/CineFlow/commit/5e5a2b09e31f9557a8f00a8b227228e07e661e8a))

## [1.29.8](https://github.com/S0lidByte/CineFlow/compare/v1.29.7...v1.29.8) (2026-08-01)


### Bug Fixes

* resolve 33 backend security, concurrency, and stream deadlock bugs ([a59bae8](https://github.com/S0lidByte/CineFlow/commit/a59bae891367b4963a4ed4433475d97ba1cc7b69))
* resolve 33 security, stream deadlock, auth, and concurrency bugs ([f816aba](https://github.com/S0lidByte/CineFlow/commit/f816abadc8231bc7b0538eaae2ba7c8684fd3d66))

## [1.29.7](https://github.com/S0lidByte/CineFlow/compare/v1.29.6...v1.29.7) (2026-08-01)


### Bug Fixes

* **core:** resolve GuidModel validation crash, response.data AttributeError, and Plex section path matching ([81d7d68](https://github.com/S0lidByte/CineFlow/commit/81d7d6855b94206285f9b25cfc89f7e69026bfc1))
* **lint:** remove unused field_validator and sniffio imports caught by pyright CI ([90a056c](https://github.com/S0lidByte/CineFlow/commit/90a056cf8bbd7174b3c5bf857ae396ecf68bf4eb))
* **plex:** check validate_account return value and probe /account endpoint for accurate token verification ([ccc137f](https://github.com/S0lidByte/CineFlow/commit/ccc137fcfb395e7038bb30cc7fccd548b00a08ab))

## [1.29.6](https://github.com/S0lidByte/CineFlow/compare/v1.29.5...v1.29.6) (2026-08-01)


### Bug Fixes

* **downloaders:** stop deferring RD downloads on VFS playback ([#220](https://github.com/S0lidByte/CineFlow/issues/220)) ([8068dd8](https://github.com/S0lidByte/CineFlow/commit/8068dd896616789b0de88901cfeaf73dd854436a))

## [1.29.5](https://github.com/S0lidByte/CineFlow/compare/v1.29.4...v1.29.5) (2026-08-01)


### Documentation

* fix stream chunk env keys in .env.example ([#218](https://github.com/S0lidByte/CineFlow/issues/218)) ([f4f6aa9](https://github.com/S0lidByte/CineFlow/commit/f4f6aa92fa755f8a7a4097024c94667ed32b9bc2))

## [1.29.4](https://github.com/S0lidByte/CineFlow/compare/v1.29.3...v1.29.4) (2026-08-01)


### Bug Fixes

* remove unused CacheDataNotFoundException import ([#216](https://github.com/S0lidByte/CineFlow/issues/216)) ([6f44802](https://github.com/S0lidByte/CineFlow/commit/6f44802b9cb73ae34cb0c4792e72cc0cf6807f2e))

## [1.29.3](https://github.com/S0lidByte/CineFlow/compare/v1.29.2...v1.29.3) (2026-08-01)


### Bug Fixes

* **vfs:** comprehensive VFS audit hardening, stream leak fix, and intro scan classification ([#213](https://github.com/S0lidByte/CineFlow/issues/213)) ([257ccc2](https://github.com/S0lidByte/CineFlow/commit/257ccc2a0af843dff5d94715f03219e00a907195))

## [1.29.2](https://github.com/S0lidByte/CineFlow/compare/v1.29.1...v1.29.2) (2026-07-30)


### Bug Fixes

* **vfs:** harden stream races, fair-usage EOF, and sync inode pinning ([#203](https://github.com/S0lidByte/CineFlow/issues/203)) ([328bbb6](https://github.com/S0lidByte/CineFlow/commit/328bbb6896daefbb26b91432540b32560e9ce804))

## [1.29.1](https://github.com/S0lidByte/CineFlow/compare/v1.29.0...v1.29.1) (2026-07-30)


### Bug Fixes

* **stream:** auto-heal saturated httpx pool without restart ([#201](https://github.com/S0lidByte/CineFlow/issues/201)) ([548fcee](https://github.com/S0lidByte/CineFlow/commit/548fcee8a4ba146b94e1a2e831bba3756d003c85))

## [1.29.0](https://github.com/S0lidByte/CineFlow/compare/v1.28.13...v1.29.0) (2026-07-30)


### Features

* **stream:** 4K no-buffer cache, prefetch, and VFS open resilience ([#198](https://github.com/S0lidByte/CineFlow/issues/198)) ([4ea886d](https://github.com/S0lidByte/CineFlow/commit/4ea886dc4dacc7c56437f8a4ca038044ba330a3e))


### Bug Fixes

* **stream:** satisfy pyright OrderedSet empty constructors ([4b86683](https://github.com/S0lidByte/CineFlow/commit/4b866832dc7863e007f4042b7b7cd995fe60c34d))
* **stream:** satisfy pyright OrderedSet empty constructors ([a509b38](https://github.com/S0lidByte/CineFlow/commit/a509b38518d31d23e26ea60431d50d41bdeafd54))

## [1.28.13](https://github.com/S0lidByte/CineFlow/compare/v1.28.12...v1.28.13) (2026-07-29)


### Bug Fixes

* **stream:** restore multi-title concurrency via cache I/O and downloader backpressure ([#196](https://github.com/S0lidByte/CineFlow/issues/196)) ([cfa3957](https://github.com/S0lidByte/CineFlow/commit/cfa395789a188d58f4c9446b8c06947855bdfab2))

## [1.28.12](https://github.com/S0lidByte/CineFlow/compare/v1.28.11...v1.28.12) (2026-07-29)


### Bug Fixes

* **vfs:** offload CDN validate and clear dead-link inflight on cancel ([#194](https://github.com/S0lidByte/CineFlow/issues/194)) ([6ec9ddf](https://github.com/S0lidByte/CineFlow/commit/6ec9ddf0d941036f558bf524b681580647b7aae2))

## [1.28.11](https://github.com/S0lidByte/CineFlow/compare/v1.28.10...v1.28.11) (2026-07-28)


### Bug Fixes

* **vfs:** single-flight dead-link open recovery to prevent FUSE unmount ([#192](https://github.com/S0lidByte/CineFlow/issues/192)) ([15c1c9d](https://github.com/S0lidByte/CineFlow/commit/15c1c9d66c5e8be16c05c8935db870080bd671e6))

## [1.28.10](https://github.com/S0lidByte/CineFlow/compare/v1.28.9...v1.28.10) (2026-07-28)


### Bug Fixes

* **vfs:** cap dead-link open recursion to prevent RecursionError ([#190](https://github.com/S0lidByte/CineFlow/issues/190)) ([6dcb692](https://github.com/S0lidByte/CineFlow/commit/6dcb69293dcb5621cbf8d17b47335a8002ec1257))

## [1.28.9](https://github.com/S0lidByte/CineFlow/compare/v1.28.8...v1.28.9) (2026-07-28)


### Bug Fixes

* **cdn:** re-scrape immediately on NXDOMAIN after failed refresh ([#188](https://github.com/S0lidByte/CineFlow/issues/188)) ([13f7580](https://github.com/S0lidByte/CineFlow/commit/13f7580f50924378ce5d3d3f1349a1113d6d0d83))

## [1.28.8](https://github.com/S0lidByte/CineFlow/compare/v1.28.7...v1.28.8) (2026-07-28)


### Bug Fixes

* **cdn:** re-scrape immediately on NXDOMAIN after failed refresh ([#186](https://github.com/S0lidByte/CineFlow/issues/186)) ([a380812](https://github.com/S0lidByte/CineFlow/commit/a38081282bcf689816e8d3f4710a5c58e9377a44))

## [1.28.7](https://github.com/S0lidByte/CineFlow/compare/v1.28.6...v1.28.7) (2026-07-28)


### Bug Fixes

* **vfs:** auto-rescrape ghost entries after persistent CDN validate failures ([#179](https://github.com/S0lidByte/CineFlow/issues/179)) ([505973e](https://github.com/S0lidByte/CineFlow/commit/505973e17a3bc8ba9a19ff579c9fbf299c8b085c))

## [1.28.6](https://github.com/S0lidByte/CineFlow/compare/v1.28.5...v1.28.6) (2026-07-28)


### Bug Fixes

* **realdebrid:** do not VFS-remove on transient unrestrict errors ([#177](https://github.com/S0lidByte/CineFlow/issues/177)) ([18dd8fc](https://github.com/S0lidByte/CineFlow/commit/18dd8fcb2c347332338b1e6a5eb135e4171ec364))

## [1.28.5](https://github.com/S0lidByte/CineFlow/compare/v1.28.4...v1.28.5) (2026-07-27)


### Bug Fixes

* **vfs:** raise DebridServiceLinkUnavailable on missing MediaEntry in DebridCDNUrl.from_filename ([18b37f6](https://github.com/S0lidByte/CineFlow/commit/18b37f6d4db81892a514f25eb1e603e301436067))

## [1.28.4](https://github.com/S0lidByte/CineFlow/compare/v1.28.3...v1.28.4) (2026-07-27)


### Bug Fixes

* **updaters:** fix service_name property, path normalization, and test fixtures ([63525bb](https://github.com/S0lidByte/CineFlow/commit/63525bbda0a248b4bd6af15d8245683eee67ef29))
* **vfs:** handle DebridServiceFairUsageLimitException in CDNUrl validate and suppress per-file log spam ([d4495cb](https://github.com/S0lidByte/CineFlow/commit/d4495cb08b845f1f6764769cda22b7e71474d396))

## [1.28.3](https://github.com/S0lidByte/CineFlow/compare/v1.28.2...v1.28.3) (2026-07-26)


### Bug Fixes

* **vfs:** hard-cap tmpfs streaming cache to prevent OOM kills ([#173](https://github.com/S0lidByte/CineFlow/issues/173)) ([ca051c0](https://github.com/S0lidByte/CineFlow/commit/ca051c0339cf4d40d58861ec87750f09614ccc63))

## [1.28.2](https://github.com/S0lidByte/CineFlow/compare/v1.28.1...v1.28.2) (2026-07-26)


### Bug Fixes

* **cache:** release index lock before disk I/O ([f13d786](https://github.com/S0lidByte/CineFlow/commit/f13d786017164ab5f0d3cc49f25c5c1c25889cd1))
* **cache:** release index lock before disk I/O ([1f5cc3e](https://github.com/S0lidByte/CineFlow/commit/1f5cc3e6826bdfba300dc064df9f33c2d6d386b0))

## [1.28.1](https://github.com/S0lidByte/CineFlow/compare/v1.28.0...v1.28.1) (2026-07-26)


### Bug Fixes

* **cdn:** re-scrape when refresh returns identical NXDOMAIN host ([#167](https://github.com/S0lidByte/CineFlow/issues/167)) ([a4ff491](https://github.com/S0lidByte/CineFlow/commit/a4ff491580c7b3b72001ce68b55e16a62f282188))

## [1.28.0](https://github.com/S0lidByte/CineFlow/compare/v1.27.0...v1.28.0) (2026-07-26)


### Features

* **ranking:** bind optional ranking_pack on library profiles ([#165](https://github.com/S0lidByte/CineFlow/issues/165)) ([da66f6d](https://github.com/S0lidByte/CineFlow/commit/da66f6d99187d9d3e3d9a7332366e6c637f239bf))


### Bug Fixes

* **subtitles:** reject OpenSubtitles wrong-title fulltext matches ([#164](https://github.com/S0lidByte/CineFlow/issues/164)) ([d911455](https://github.com/S0lidByte/CineFlow/commit/d9114551c68a1e27d3e38c5cb3f28e0136b636a4))

## [1.27.0](https://github.com/S0lidByte/CineFlow/compare/v1.26.1...v1.27.0) (2026-07-26)


### Features

* **scrapers:** add StremThru Torznab scraper ([#162](https://github.com/S0lidByte/CineFlow/issues/162)) ([ae8ec20](https://github.com/S0lidByte/CineFlow/commit/ae8ec206a4d7f11dc4d913a042ebd7fb89196238))

## [1.26.1](https://github.com/S0lidByte/CineFlow/compare/v1.26.0...v1.26.1) (2026-07-26)


### Bug Fixes

* **downloaders:** treat existing filesystem_entry as match noop ([#160](https://github.com/S0lidByte/CineFlow/issues/160)) ([d20c22b](https://github.com/S0lidByte/CineFlow/commit/d20c22bc65b39feaecfb40e45532cfe568ce8cf6))

## [1.26.0](https://github.com/S0lidByte/CineFlow/compare/v1.25.0...v1.26.0) (2026-07-26)


### Features

* **settings:** add connection test probes for key integrations ([#158](https://github.com/S0lidByte/CineFlow/issues/158)) ([889cf20](https://github.com/S0lidByte/CineFlow/commit/889cf207a12770b889a2f4f7f906a315b5d266fe))

## [1.25.0](https://github.com/S0lidByte/CineFlow/compare/v1.24.2...v1.25.0) (2026-07-26)


### Features

* **stats:** expose capped needs_attention queue for dashboard ([#156](https://github.com/S0lidByte/CineFlow/issues/156)) ([fa15e15](https://github.com/S0lidByte/CineFlow/commit/fa15e15e0a94f9bc5e9242e5472fe18fdf768913))

## [1.24.2](https://github.com/S0lidByte/CineFlow/compare/v1.24.1...v1.24.2) (2026-07-26)


### Bug Fixes

* **ranking:** anime-aware overrides + SubDL provider ([#154](https://github.com/S0lidByte/CineFlow/issues/154)) ([f653708](https://github.com/S0lidByte/CineFlow/commit/f6537083eb6bf1abb43f359fc0de40a6d835726b))

## [1.24.1](https://github.com/S0lidByte/CineFlow/compare/v1.24.0...v1.24.1) (2026-07-26)


### Bug Fixes

* **cdn:** refresh unrestricted URL on ConnectError/timeout ([#152](https://github.com/S0lidByte/CineFlow/issues/152)) ([83c9d79](https://github.com/S0lidByte/CineFlow/commit/83c9d792360764c7c38a8b2ea5ff353f4738cd86))

## [1.24.0](https://github.com/S0lidByte/CineFlow/compare/v1.23.0...v1.24.0) (2026-07-26)


### Features

* **stream:** sample high-frequency STREAM trace logs ([#150](https://github.com/S0lidByte/CineFlow/issues/150)) ([fff3d5d](https://github.com/S0lidByte/CineFlow/commit/fff3d5da4e8cd6f09c0ca277a1b4b748e359f6ac))

## [1.23.0](https://github.com/S0lidByte/CineFlow/compare/v1.22.0...v1.23.0) (2026-07-26)


### Features

* **ranking:** add independent anime ranking pack ([#148](https://github.com/S0lidByte/CineFlow/issues/148)) ([f9935c6](https://github.com/S0lidByte/CineFlow/commit/f9935c6690bd2efa46fe5de65b060594533d3ca0))

## [1.22.0](https://github.com/S0lidByte/CineFlow/compare/v1.21.0...v1.22.0) (2026-07-26)


### Features

* **plex:** sync media.scrobble to Trakt watched history ([#146](https://github.com/S0lidByte/CineFlow/issues/146)) ([59e1dcb](https://github.com/S0lidByte/CineFlow/commit/59e1dcb15c8ef957b10527d53a142400a8c7156c))

## [1.21.0](https://github.com/S0lidByte/CineFlow/compare/v1.20.0...v1.21.0) (2026-07-26)


### Features

* **plex:** add scrobble webhook dry-run with GUID mapping ([#144](https://github.com/S0lidByte/CineFlow/issues/144)) ([32ec45d](https://github.com/S0lidByte/CineFlow/commit/32ec45dc5a3135fbf84cdbf4fb86ea44cbdcabcf))
* **trakt:** refresh OAuth access tokens on 401 ([#143](https://github.com/S0lidByte/CineFlow/issues/143)) ([4839f23](https://github.com/S0lidByte/CineFlow/commit/4839f23fcb2ef324c36137ae95fe1536863ee465))

## [1.20.0](https://github.com/S0lidByte/CineFlow/compare/v1.19.3...v1.20.0) (2026-07-25)


### Features

* **media:** persist MediaItem.runtime for bitrate floors ([#141](https://github.com/S0lidByte/CineFlow/issues/141)) ([5e8e167](https://github.com/S0lidByte/CineFlow/commit/5e8e1671cad45447ec21e102af48db36b83d31bf))

## [1.19.3](https://github.com/S0lidByte/CineFlow/compare/v1.19.2...v1.19.3) (2026-07-25)


### Bug Fixes

* **trakt:** send OAuth token exchange as JSON body ([#139](https://github.com/S0lidByte/CineFlow/issues/139)) ([3b3444a](https://github.com/S0lidByte/CineFlow/commit/3b3444a972efd5c0dc1af973d346dd3f437f17dd))

## [1.19.2](https://github.com/S0lidByte/CineFlow/compare/v1.19.1...v1.19.2) (2026-07-25)


### Bug Fixes

* **realdebrid:** rate-limit fair-usage warnings during cooldown ([#137](https://github.com/S0lidByte/CineFlow/issues/137)) ([3b179b9](https://github.com/S0lidByte/CineFlow/commit/3b179b9b7b9f0f7faa29665ee5b1be8a87016440))

## [1.19.1](https://github.com/S0lidByte/CineFlow/compare/v1.19.0...v1.19.1) (2026-07-25)


### Bug Fixes

* **scrapers:** accept arc subtitle title aliases for anime and series releases ([2f3e982](https://github.com/S0lidByte/CineFlow/commit/2f3e982404ad7cbaa03e7a93d767b7651928723b))
* **scrapers:** accept arc subtitle title aliases for anime and series releases ([061803f](https://github.com/S0lidByte/CineFlow/commit/061803f92bf0820f50fa7cb5765c3777e8ce582e))

## [1.19.0](https://github.com/S0lidByte/CineFlow/compare/v1.18.1...v1.19.0) (2026-07-25)


### Features

* **scraping:** remake aliases, Trakt OAuth helpers, soft VFS reinit ([#134](https://github.com/S0lidByte/CineFlow/issues/134)) ([e5ebfdb](https://github.com/S0lidByte/CineFlow/commit/e5ebfdb554dc36af954d9c61b2cda8bcd419e614))

## [1.18.1](https://github.com/S0lidByte/CineFlow/compare/v1.18.0...v1.18.1) (2026-07-25)


### Bug Fixes

* **ranking:** bound aliases and reject non-finite bitrate runtimes ([#132](https://github.com/S0lidByte/CineFlow/issues/132)) ([03f6363](https://github.com/S0lidByte/CineFlow/commit/03f6363756495dfa1e57a2864c2d6750c2d46bd0))

## [1.18.0](https://github.com/S0lidByte/CineFlow/compare/v1.17.0...v1.18.0) (2026-07-25)


### Features

* **ranking:** scrape funnel API, matching modes, and bitrate floors ([#130](https://github.com/S0lidByte/CineFlow/issues/130)) ([4368047](https://github.com/S0lidByte/CineFlow/commit/4368047717cd335f622251e1f534e5e8551a8361))

## [1.17.0](https://github.com/S0lidByte/CineFlow/compare/v1.16.3...v1.17.0) (2026-07-25)


### Features

* **ranking:** validate patterns and enrich Ranking Studio API ([#127](https://github.com/S0lidByte/CineFlow/issues/127)) ([6a4a61f](https://github.com/S0lidByte/CineFlow/commit/6a4a61f8405e0444e233451e07fe70aa2f199566))

## [1.16.3](https://github.com/S0lidByte/CineFlow/compare/v1.16.2...v1.16.3) (2026-07-25)


### Bug Fixes

* **scrapers:** bucket RTN title mismatches + quiet Trakt skip logs ([#125](https://github.com/S0lidByte/CineFlow/issues/125)) ([3cb7b79](https://github.com/S0lidByte/CineFlow/commit/3cb7b79f252f56e5f2eb5892cd77f7442c95b760))

## [1.16.2](https://github.com/S0lidByte/CineFlow/compare/v1.16.1...v1.16.2) (2026-07-25)


### Bug Fixes

* **trakt:** use Settings Client ID for trakt-api-key header ([#123](https://github.com/S0lidByte/CineFlow/issues/123)) ([c0e7d39](https://github.com/S0lidByte/CineFlow/commit/c0e7d39f19b669b1557eb70537a50b42dddc5709))

## [1.16.1](https://github.com/S0lidByte/CineFlow/compare/v1.16.0...v1.16.1) (2026-07-25)


### Bug Fixes

* **vfs:** stop /metrics from awaiting trio Cache.stats under asyncio ([#121](https://github.com/S0lidByte/CineFlow/issues/121)) ([0b99f34](https://github.com/S0lidByte/CineFlow/commit/0b99f34d4897cbd960ca0266c380c26ddb2ac54b))

## [1.16.0](https://github.com/S0lidByte/CineFlow/compare/v1.15.0...v1.16.0) (2026-07-25)


### Features

* **vfs:** expose Prometheus mirrors of streaming cache metrics ([#119](https://github.com/S0lidByte/CineFlow/issues/119)) ([8f1af2d](https://github.com/S0lidByte/CineFlow/commit/8f1af2df02531d11f7d911f3c02fb71886914385))

## [1.15.0](https://github.com/S0lidByte/CineFlow/compare/v1.14.1...v1.15.0) (2026-07-25)


### Features

* **scrapers:** add settings-gated anime ranking soft-opt-in ([#117](https://github.com/S0lidByte/CineFlow/issues/117)) ([92b9afa](https://github.com/S0lidByte/CineFlow/commit/92b9afa181a061c3b1a13f3777330e7f1691ef0a))

## [1.14.1](https://github.com/S0lidByte/CineFlow/compare/v1.14.0...v1.14.1) (2026-07-25)


### Bug Fixes

* **media:** make blacklist_stream idempotent for existing relations ([#115](https://github.com/S0lidByte/CineFlow/issues/115)) ([6c83ee0](https://github.com/S0lidByte/CineFlow/commit/6c83ee06793c6fd89f02ba6585ef9deafd32f604))

## [1.14.0](https://github.com/S0lidByte/CineFlow/compare/v1.13.0...v1.14.0) (2026-07-25)


### Features

* **scrapers:** add log-only scrape funnel telemetry ([#113](https://github.com/S0lidByte/CineFlow/issues/113)) ([cf5ba7d](https://github.com/S0lidByte/CineFlow/commit/cf5ba7d67ab0fdedd49f509016144ec9ec2d9f8e))

## [1.13.0](https://github.com/S0lidByte/CineFlow/compare/v1.12.8...v1.13.0) (2026-07-25)


### Features

* **vfs:** expose stream tolerances and flush sync invalidations ([#111](https://github.com/S0lidByte/CineFlow/issues/111)) ([7fee7c9](https://github.com/S0lidByte/CineFlow/commit/7fee7c938a3ca27baee92a37dec02f23cf1fd3b1))

## [1.12.8](https://github.com/S0lidByte/CineFlow/compare/v1.12.7...v1.12.8) (2026-07-24)


### Bug Fixes

* **realdebrid:** treat 429/5xx as cooldown, not stream blacklist ([#109](https://github.com/S0lidByte/CineFlow/issues/109)) ([d9187f1](https://github.com/S0lidByte/CineFlow/commit/d9187f1399679922fb41cb22bff5766c58a5cae3))

## [1.12.7](https://github.com/S0lidByte/CineFlow/compare/v1.12.6...v1.12.7) (2026-07-24)


### Bug Fixes

* **event-manager:** clear running before next-stage handoff ([#107](https://github.com/S0lidByte/CineFlow/issues/107)) ([468dc42](https://github.com/S0lidByte/CineFlow/commit/468dc4234c782a5ef8e0c29212d6212210c48a96))

## [1.12.6](https://github.com/S0lidByte/CineFlow/compare/v1.12.5...v1.12.6) (2026-07-24)


### Bug Fixes

* **event-manager:** track running jobs before execution ([#105](https://github.com/S0lidByte/CineFlow/issues/105)) ([bfe694b](https://github.com/S0lidByte/CineFlow/commit/bfe694b75ef6d50edba3fc453ab365f52f6480d5))

## [1.12.5](https://github.com/S0lidByte/CineFlow/compare/v1.12.4...v1.12.5) (2026-07-24)


### Bug Fixes

* **security:** harden CORS, auth, DB reset, HLS, and CI gates ([#103](https://github.com/S0lidByte/CineFlow/issues/103)) ([cfda088](https://github.com/S0lidByte/CineFlow/commit/cfda0884e7b9f7435a33d9a33ef5bc0e357de1c2))

## [1.12.4](https://github.com/S0lidByte/CineFlow/compare/v1.12.3...v1.12.4) (2026-07-24)


### Bug Fixes

* **scraper:** require season match for episode torrents ([#101](https://github.com/S0lidByte/CineFlow/issues/101)) ([955673d](https://github.com/S0lidByte/CineFlow/commit/955673d2978799cf67d4171f8ca06f18e9b2d3eb))

## [1.12.3](https://github.com/S0lidByte/CineFlow/compare/v1.12.2...v1.12.3) (2026-07-24)


### Bug Fixes

* **downloader:** apply exhaustion backoff when MAX_STREAMS empties streams ([#99](https://github.com/S0lidByte/CineFlow/issues/99)) ([1001183](https://github.com/S0lidByte/CineFlow/commit/1001183846f33e761839d98fd6662404bed57db4))

## [1.12.2](https://github.com/S0lidByte/CineFlow/compare/v1.12.1...v1.12.2) (2026-07-24)


### Bug Fixes

* **downloader:** stop scrape/download hot loop on stream exhaustion ([#97](https://github.com/S0lidByte/CineFlow/issues/97)) ([ff07ae7](https://github.com/S0lidByte/CineFlow/commit/ff07ae7d4a3160ae4e7e23a383d7095eb03f8011))

## [1.12.1](https://github.com/S0lidByte/CineFlow/compare/v1.12.0...v1.12.1) (2026-07-23)


### Bug Fixes

* **program:** stop optional content from freezing the scrape queue ([#95](https://github.com/S0lidByte/CineFlow/issues/95)) ([871d42a](https://github.com/S0lidByte/CineFlow/commit/871d42a5c565e0c4c2756f95f8812eb42282fd4a))

## [1.12.0](https://github.com/S0lidByte/CineFlow/compare/v1.11.1...v1.12.0) (2026-07-23)


### Features

* **api:** ranking meta and release tester endpoints ([#93](https://github.com/S0lidByte/CineFlow/issues/93)) ([981eaf7](https://github.com/S0lidByte/CineFlow/commit/981eaf7428baecf0d2bcdd4593cc1443097a56f4))

## [1.11.1](https://github.com/S0lidByte/CineFlow/compare/v1.11.0...v1.11.1) (2026-07-23)


### Performance Improvements

* **tmdb,items:** persistent httpx client pool, cache headers, retry_library exclusion ([1582a2c](https://github.com/S0lidByte/CineFlow/commit/1582a2c60f388b2b89b319a86a7cfef329cddac0))

## [1.11.0](https://github.com/S0lidByte/CineFlow/compare/v1.10.0...v1.11.0) (2026-07-23)


### Features

* **settings:** enrich ranking schema with deny-key descriptions and pyright typing ([91f39ce](https://github.com/S0lidByte/CineFlow/commit/91f39ce64e87ff8874bbeb35132fc4df08fd69ff))


### Bug Fixes

* **scheduler:** suppress autoflush during reindex merge ([6a14195](https://github.com/S0lidByte/CineFlow/commit/6a141959bb1144cb1a01db1df000e1daa86b3116))


### Performance Improvements

* batch retry_library, offload sync FastAPI I/O, and RTN parse optimizations ([0207895](https://github.com/S0lidByte/CineFlow/commit/020789554d3c674f5e56765916a01a28d1bdd8a0))

## [1.10.0](https://github.com/S0lidByte/CineFlow/compare/v1.9.4...v1.10.0) (2026-07-21)


### Features

* **settings:** enrich ranking schema with deny-key descriptions ([#85](https://github.com/S0lidByte/CineFlow/issues/85)) ([9fa1fc1](https://github.com/S0lidByte/CineFlow/commit/9fa1fc1ebb640c2885143d57bd84479dd655d991))

## [1.9.4](https://github.com/S0lidByte/CineFlow/compare/v1.9.3...v1.9.4) (2026-07-20)


### Bug Fixes

* **docker:** harden Postgres healthcheck and add prod smoke compose ([ffe98f1](https://github.com/S0lidByte/CineFlow/commit/ffe98f1d8c40194c35c83e60a99b48ede04b06ce))
* **docker:** harden Postgres healthcheck and add prod smoke compose ([f31d98e](https://github.com/S0lidByte/CineFlow/commit/f31d98e6eb6707bd14cc96ef0d5de21fc0ef3e6b))
* **docker:** resolve riven-db via Compose service DNS ([919845c](https://github.com/S0lidByte/CineFlow/commit/919845c47fce62d2998655f1b173c0743a530dac))
* **docker:** resolve riven-db via Compose service DNS ([cb156b3](https://github.com/S0lidByte/CineFlow/commit/cb156b3ee13a064a0af226281c67ace345de3c0d))
* **scheduler:** suppress autoflush during reindex merge ([#84](https://github.com/S0lidByte/CineFlow/issues/84)) ([ba983a8](https://github.com/S0lidByte/CineFlow/commit/ba983a8ddbed10cd31f74995ba51322b8790e371))
* sync uv.lock package version to 1.9.3 ([d9391bb](https://github.com/S0lidByte/CineFlow/commit/d9391bb08d573af693dc1954c561263da1e35ff3))

## [1.9.3](https://github.com/S0lidByte/CineFlow/compare/v1.9.2...v1.9.3) (2026-07-20)


### Bug Fixes

* **docker:** tolerate Postgres recovery in DB healthcheck ([#79](https://github.com/S0lidByte/CineFlow/issues/79)) ([6a77050](https://github.com/S0lidByte/CineFlow/commit/6a77050b5872bf163f7586a6155d9844f525ffbb))

## [1.9.2](https://github.com/S0lidByte/CineFlow/compare/v1.9.1...v1.9.2) (2026-07-20)


### Bug Fixes

* retry Postgres connections during recovery mode ([#77](https://github.com/S0lidByte/CineFlow/issues/77)) ([6394df1](https://github.com/S0lidByte/CineFlow/commit/6394df10d165b2f4dda036aa4061919e884a0e96))

## [1.9.1](https://github.com/S0lidByte/CineFlow/compare/v1.9.0...v1.9.1) (2026-07-20)


### Performance Improvements

* retry batch, I/O hygiene, incremental scrape parse ([#75](https://github.com/S0lidByte/CineFlow/issues/75)) ([0043b6f](https://github.com/S0lidByte/CineFlow/commit/0043b6f02008c9a4dbbd7df7f97b90147b3c137c))

## [1.9.0](https://github.com/S0lidByte/CineFlow/compare/v1.8.0...v1.9.0) (2026-07-20)


### Features

* make opensubtitles subtitle config dynamic ([3890374](https://github.com/S0lidByte/CineFlow/commit/3890374a76619f776a01edf99d470e2a0f5a8c9a))


### Bug Fixes

* add secure tmdb proxy ([e3ae3af](https://github.com/S0lidByte/CineFlow/commit/e3ae3afa5aa201a978c3a46365534530b6420ccb))
* allow empty ids on retry_library response ([194df4c](https://github.com/S0lidByte/CineFlow/commit/194df4c23a8eabb38f6983e7003d71d0851d6642))
* allow empty ids on retry_library response ([69ac807](https://github.com/S0lidByte/CineFlow/commit/69ac8077a71428f4e90b102060a13e70aa470612))
* clear remaining Verify pyright errors ([251301c](https://github.com/S0lidByte/CineFlow/commit/251301c813d96faeba454b14988a78474fb904a0))
* default opensubtitles to anonymous fallback ([e726663](https://github.com/S0lidByte/CineFlow/commit/e72666377f89c4b394908f96996e9b2d8d56781e))
* stabilize Verify pyright gate ([7a5ab9f](https://github.com/S0lidByte/CineFlow/commit/7a5ab9fd8f526b2c839783783685678123d3fdde))
* stabilize Verify pyright gate ([391cfcd](https://github.com/S0lidByte/CineFlow/commit/391cfcdff7b10d8ffc44577407a179c6aa005ddb))

## [1.8.0](https://github.com/S0lidByte/CineFlow/compare/v1.7.5...v1.8.0) (2026-05-24)


### Features

* target episodes in auto scrape ([55b595b](https://github.com/S0lidByte/CineFlow/commit/55b595b620737e4835b2ccd2d349ab427bffb012))

## [1.7.5](https://github.com/S0lidByte/CineFlow/compare/v1.7.4...v1.7.5) (2026-05-24)


### Bug Fixes

* close backend static analysis gaps ([c110228](https://github.com/S0lidByte/CineFlow/commit/c11022881f4b69df7a5ecf747b87d698bdc176d5))

## [1.7.4](https://github.com/S0lidByte/CineFlow/compare/v1.7.3...v1.7.4) (2026-05-24)


### Bug Fixes

* **lint:** apply ruff fixes and update dependencies ([75027f5](https://github.com/S0lidByte/CineFlow/commit/75027f5e994f2d0bfdc378bb6889aa61daf8cc67))
* **vfs:** resolve FUSEError pickling and fair usage block loops ([33bc068](https://github.com/S0lidByte/CineFlow/commit/33bc068cb052b6d72af94f5535ef6d4e6d9be63d))

## [1.7.3](https://github.com/S0lidByte/CineFlow/compare/v1.7.2...v1.7.3) (2026-04-04)


### Bug Fixes

* **scrape:** make ranking_overrides a plain string query param to fix FastAPI AssertionError on Python 3.13 ([f72f169](https://github.com/S0lidByte/CineFlow/commit/f72f16902335b7b4d612673465f0f4453b782417))
* **vfs:** clean up duplicate FUSE mount in entrypoint ([a351971](https://github.com/S0lidByte/CineFlow/commit/a3519714034a3e42aeae1e9a0251f78de7e2832f))

## [1.2.1](https://github.com/S0lidByte/CineFlow/compare/v1.7.2...v1.2.1) (2026-04-03)


### ⚠ BREAKING CHANGES

* **migrations:** This is a destructive migration that resets the database and rebuilds the schema.
* **db:** Database schema change requires migration or fresh database
* introduce rivenvfs, get rid of that pesky rclone mount and symlinks
* seperate from trakt to tvdb and tmdb indexers
* Torbox Removal ([#971](https://github.com/S0lidByte/CineFlow/issues/971))

### Features

* !prefix filter for libraries, improve path generations and rivenfs api, fix subtitles generation for library paths ([30c6d97](https://github.com/S0lidByte/CineFlow/commit/30c6d97330810308958951f3cf0810a790757fe9))
* Add 6th retry attempt to symlinker ([#926](https://github.com/S0lidByte/CineFlow/issues/926)) ([6d43d7f](https://github.com/S0lidByte/CineFlow/commit/6d43d7f34bacb82ad8e2cca08f6ab15c6b3a2e2c))
* add aiostreams scraper and fix mediafusion scraper & update schemas ([#1340](https://github.com/S0lidByte/CineFlow/issues/1340)) ([e221e50](https://github.com/S0lidByte/CineFlow/commit/e221e5033e09355af6867f1f59cc0d39706d39f5))
* add custom title and IMDB ID parameters to scrape endpoints ([#1319](https://github.com/S0lidByte/CineFlow/issues/1319)) ([ca03d85](https://github.com/S0lidByte/CineFlow/commit/ca03d8529b4ff76619a1190ce4375a42d6d84e53))
* add debug and db related endpoints ([#1321](https://github.com/S0lidByte/CineFlow/issues/1321)) ([3c7e26d](https://github.com/S0lidByte/CineFlow/commit/3c7e26d899d02f737bf05b9b1c010b083db89764))
* add denied reasoning when trashing torrents and added adult parsing ([#888](https://github.com/S0lidByte/CineFlow/issues/888)) ([d3b5293](https://github.com/S0lidByte/CineFlow/commit/d3b5293dfdb07c7466ff77f7dba16754fbfa7d79))
* add extended websocket support ([#1007](https://github.com/S0lidByte/CineFlow/issues/1007)) ([16ac0e4](https://github.com/S0lidByte/CineFlow/commit/16ac0e482b3f64edca4f02e9bd224c90c9c255ec))
* add handling of aliases for movies/shows via Trakt ([#1248](https://github.com/S0lidByte/CineFlow/issues/1248)) ([dc76e51](https://github.com/S0lidByte/CineFlow/commit/dc76e51d1a5de76af73a9ac22f066f67e6727b3e))
* add HLS streaming ([895a0b5](https://github.com/S0lidByte/CineFlow/commit/895a0b5f7515d6713f599419be6b7725581e7d5e))
* add manual torrent adding ([#785](https://github.com/S0lidByte/CineFlow/issues/785)) ([acb22ce](https://github.com/S0lidByte/CineFlow/commit/acb22ce9bb54a09a542e1a587181eb731700243e))
* Add Most Wanted items from Trakt ([#777](https://github.com/S0lidByte/CineFlow/issues/777)) ([325df42](https://github.com/S0lidByte/CineFlow/commit/325df42989e8d6d841ab625284c54d78b9dc02d1))
* add pause and failed states. fixed mediafusion. added more logging to parsing. ([#977](https://github.com/S0lidByte/CineFlow/issues/977)) ([2dc1498](https://github.com/S0lidByte/CineFlow/commit/2dc14984dc467d5c800fc7060cf97163441e5d90))
* add poster path to MediaItem ([#1225](https://github.com/S0lidByte/CineFlow/issues/1225)) ([3f6d383](https://github.com/S0lidByte/CineFlow/commit/3f6d3830a3e4748ebca1ad6c1623e9abbb0ea78c))
* add proxy_url to torrentio ([#994](https://github.com/S0lidByte/CineFlow/issues/994)) ([d1ad6fd](https://github.com/S0lidByte/CineFlow/commit/d1ad6fdab429ac24ddf8d309e33a5696e88bd9ac))
* add rate limiting tests and update dependencies ([#857](https://github.com/S0lidByte/CineFlow/issues/857)) ([27c8534](https://github.com/S0lidByte/CineFlow/commit/27c8534f3084404f80e6bf8fc01b1be0b9d98ad8))
* add reindexing of movie/shows in unreleased or ongoing state ([139d936](https://github.com/S0lidByte/CineFlow/commit/139d936442de4d5a37e32fb482beb2e65557464c))
* add retry policy and connection pool configuration to request utils ([#864](https://github.com/S0lidByte/CineFlow/issues/864)) ([1713a51](https://github.com/S0lidByte/CineFlow/commit/1713a5169805cabcc828b3f82204c05f796a9aa6))
* add RIVEN_SETTINGS_FILENAME env ([#993](https://github.com/S0lidByte/CineFlow/issues/993)) ([2eb98ca](https://github.com/S0lidByte/CineFlow/commit/2eb98cad97190650fddd8cfb54ff4353641312f2))
* add state to calendar items ([5413261](https://github.com/S0lidByte/CineFlow/commit/5413261efdc7a8c2d32c9824382345d6e83fb138))
* Add TorBox downloader to Riven ([#1074](https://github.com/S0lidByte/CineFlow/issues/1074)) ([9875109](https://github.com/S0lidByte/CineFlow/commit/9875109e25c3c67cc3cdcd2cd450547dce365854))
* add TRAKT_API_CLIENT_ID env to override the default trakt client id used by trakt indexer ([7fd087f](https://github.com/S0lidByte/CineFlow/commit/7fd087f7b46cde4b6542f1d57ca394a1b4bf28ca))
* added upload logs endpoint to be used by frontend ([3ad6cae](https://github.com/S0lidByte/CineFlow/commit/3ad6caeb6b0299cf60314ca2f87a76e30eba57be))
* alldebrid provider, remove dead code etc... ([2002e85](https://github.com/S0lidByte/CineFlow/commit/2002e85dbe2c193a64d36154d33f7578fbb690ff))
* **api:** added reindex api route to manually reindex items ([ed80503](https://github.com/S0lidByte/CineFlow/commit/ed80503d106e510966040915742e16dfeb7603e7))
* auth bearer authentication ([0de32fd](https://github.com/S0lidByte/CineFlow/commit/0de32fd9e7255c8c91aae4cecb428cabe180aea9))
* **backend:** implement comprehensive audit fixes for performance and stability ([ded391c](https://github.com/S0lidByte/CineFlow/commit/ded391ca90a4ad623bb9e653497f624b8b54ef42))
* **calendar:** overhaul calendar api bounds, add deduplication guard and ui tweaks ([b5d95ac](https://github.com/S0lidByte/CineFlow/commit/b5d95acea790c2aa51b5acfd1c4a40a925f32b7a))
* custom naming, standardize media metadata ([#1243](https://github.com/S0lidByte/CineFlow/issues/1243)) ([d18a318](https://github.com/S0lidByte/CineFlow/commit/d18a318959549f3333ec6d881cf76eb797c9e20e))
* database migrations, so long db resets ([#858](https://github.com/S0lidByte/CineFlow/issues/858)) ([14e818f](https://github.com/S0lidByte/CineFlow/commit/14e818f1b84870ce7cd0af62319685a62cc32c1a))
* debrid-link downloader support ([b9ec1ee](https://github.com/S0lidByte/CineFlow/commit/b9ec1eedf06285d7a46b6cc563724b2d5c98345a))
* enhance release-please observability in backend ([335c732](https://github.com/S0lidByte/CineFlow/commit/335c73296645c385244b1cb511572a0546e54678))
* enhance session management and event processing ([#842](https://github.com/S0lidByte/CineFlow/issues/842)) ([13aa94e](https://github.com/S0lidByte/CineFlow/commit/13aa94e5587661770d385d634fa1a3cef9b0d882))
* filesize filter ([d2f8374](https://github.com/S0lidByte/CineFlow/commit/d2f8374ae95fc763842750a67d1d9b9f3c545a8d))
* fix ffmpeg shell injection and bump starlette ([a89bc78](https://github.com/S0lidByte/CineFlow/commit/a89bc7803662ad6b0985908c294796ccd677ac20))
* force asyncio backend detection in HTTP clients using sniffio to prevent conflicts with other async libraries ([#1330](https://github.com/S0lidByte/CineFlow/issues/1330)) ([2aeae95](https://github.com/S0lidByte/CineFlow/commit/2aeae9504a06e81a6850db63c680f7770d2fd3ba))
* implement filesize validation for movies and episodes ([#869](https://github.com/S0lidByte/CineFlow/issues/869)) ([d1041db](https://github.com/S0lidByte/CineFlow/commit/d1041db78c295873f8f5cf572d9f296704c85506))
* implement proper ratelimiting for services ([0b8b3e7](https://github.com/S0lidByte/CineFlow/commit/0b8b3e72eaef37b00f7208c80158d5e63a9ebebd))
* include IMDb, TMDb, and TVDb IDs in state change notifications to make correlation with frontend item possible ([ba0b345](https://github.com/S0lidByte/CineFlow/commit/ba0b3451b0b738a7dbd84859bbd7290b678c0346))
* **indexer:** add automatic attribute inheritance and TVDB status tracking ([a6df95c](https://github.com/S0lidByte/CineFlow/commit/a6df95cb9f045982edcda8e56eb7edcccfc93acd))
* **indexer:** add in-place reindexing for ongoing items and legacy shows without status ([7846539](https://github.com/S0lidByte/CineFlow/commit/78465398f53d8f82003e2389375dd2a3eb64cef4))
* integrate dependency injection with kink library ([#859](https://github.com/S0lidByte/CineFlow/issues/859)) ([ed5fb2c](https://github.com/S0lidByte/CineFlow/commit/ed5fb2cb1a33ad00fa332c11bbbcd67017fe9695))
* introduce rivenvfs, get rid of that pesky rclone mount and symlinks ([722c7c4](https://github.com/S0lidByte/CineFlow/commit/722c7c475380e57b7dc8f2bc5961cff4f61ab394))
* log all ranking denied reasons on trace for better debugging ([#1329](https://github.com/S0lidByte/CineFlow/issues/1329)) ([f4bb33a](https://github.com/S0lidByte/CineFlow/commit/f4bb33a43f9000e9fbaaefd18533aa4fac17cde0))
* **logs:** expose log settings for users ([#1182](https://github.com/S0lidByte/CineFlow/issues/1182)) ([2001362](https://github.com/S0lidByte/CineFlow/commit/20013620153276d910333e7bd736c65672ffee9e))
* manual scraping ([#1288](https://github.com/S0lidByte/CineFlow/issues/1288)) ([1a47d92](https://github.com/S0lidByte/CineFlow/commit/1a47d926ba599465bee9754fb16341805fd8a120))
* metadata based libraries ([fc98477](https://github.com/S0lidByte/CineFlow/commit/fc984773b4aa8006949e79e282beba3f889f6869))
* move to uv ([#1218](https://github.com/S0lidByte/CineFlow/issues/1218)) ([3b48001](https://github.com/S0lidByte/CineFlow/commit/3b480015c8969d5c12c3bfc9e7170266202a9495))
* new file streaming endpoint ([#1304](https://github.com/S0lidByte/CineFlow/issues/1304)) ([2542806](https://github.com/S0lidByte/CineFlow/commit/2542806271d7c4ca3967d87c2fa034447107925a))
* **notifications:** add SSE event publishing for completed media items ([#1183](https://github.com/S0lidByte/CineFlow/issues/1183)) ([582778e](https://github.com/S0lidByte/CineFlow/commit/582778ed507419314bafb8daa543acc48b273161))
* **post-processing:** implement media analysis and enhance subtitle services ([a0a459e](https://github.com/S0lidByte/CineFlow/commit/a0a459e631926c2cba81e4630b6a1608980e0ba7))
* requests second pass ([#848](https://github.com/S0lidByte/CineFlow/issues/848)) ([d41c2ff](https://github.com/S0lidByte/CineFlow/commit/d41c2ff33cc1e88325da6c8f9e10c24199eeb291))
* schedule new releases and reindex on time ([#1209](https://github.com/S0lidByte/CineFlow/issues/1209)) ([b4123b7](https://github.com/S0lidByte/CineFlow/commit/b4123b702e59fe023949c689f41169f8eb16875d))
* **scrapers:** enhance and unify infohash extraction logic ([1fe201a](https://github.com/S0lidByte/CineFlow/commit/1fe201a876a4c79034b48ece10bbc9e33ad6e2e5))
* **scrapers:** parallel infohash fetching on prowlarr/jackett ([#1241](https://github.com/S0lidByte/CineFlow/issues/1241)) ([7b81d9a](https://github.com/S0lidByte/CineFlow/commit/7b81d9a7117fa6955a2fdbfb565ec16ed4bd4ee5))
* seperate from trakt to tvdb and tmdb indexers ([7e7dcc5](https://github.com/S0lidByte/CineFlow/commit/7e7dcc59aabc90567b6135ce15827b483293bcd8))
* set the media type when performing search ([#1110](https://github.com/S0lidByte/CineFlow/issues/1110)) ([16ada64](https://github.com/S0lidByte/CineFlow/commit/16ada643305024ac3e1b3b7f8defc1faef6aa77e))
* settings api improvement ([#1333](https://github.com/S0lidByte/CineFlow/issues/1333)) ([f777d05](https://github.com/S0lidByte/CineFlow/commit/f777d055cf01fa756a6aedbb632893d36212dd94))
* **settings:** preserve field descriptions in JSON schema and enable live-coding volume mapping ([3578f45](https://github.com/S0lidByte/CineFlow/commit/3578f45de6c32043b8cc22eaf120a212c0a01874))
* stream management endpoints ([d75149e](https://github.com/S0lidByte/CineFlow/commit/d75149eb5b246bf7312ddb3d3fac85417e2cb215))
* switch to streaming over chunking ([#1217](https://github.com/S0lidByte/CineFlow/issues/1217)) ([77c8e9d](https://github.com/S0lidByte/CineFlow/commit/77c8e9d49ebb4b5fb2cf48cee7c852ad7dfe5b1b))
* trigger release-please with real file changes in backend ([456daf4](https://github.com/S0lidByte/CineFlow/commit/456daf48dfd2cef526e5fdbce39a88cccd244393))
* use httpx for stream requests ([#1202](https://github.com/S0lidByte/CineFlow/issues/1202)) ([e588a60](https://github.com/S0lidByte/CineFlow/commit/e588a6053e082ec883fb86a3d45526cc40dddb56))
* we now server sse via /stream ([efbc471](https://github.com/S0lidByte/CineFlow/commit/efbc471e4f4429c098df2a601b3f3c42b98afbb7))


### Bug Fixes

* /remove vfs entries recursively ([391c5ef](https://github.com/S0lidByte/CineFlow/commit/391c5ef7573f9d35bc6438ce648d2bc58d70bc11))
* add alldebrid as option in mediafusion ([42829a2](https://github.com/S0lidByte/CineFlow/commit/42829a2e245169443187ca581bf2dce190f1c7c9))
* add cache status on manual scrape (revert) ([26b85d8](https://github.com/S0lidByte/CineFlow/commit/26b85d862aab7109bc8eaf9e3cccaa1e76109c80))
* add calendar and parse endpoints ([78445af](https://github.com/S0lidByte/CineFlow/commit/78445af572152a0f45e68efedefd33b9b436fbf6))
* add default value for API_KEY ([bc6ff28](https://github.com/S0lidByte/CineFlow/commit/bc6ff28ff5b1d1632f2dd2ca64743c4012ccc396))
* add description and minor fixes for setting models ([#1185](https://github.com/S0lidByte/CineFlow/issues/1185)) ([888f1e5](https://github.com/S0lidByte/CineFlow/commit/888f1e5b27a77477d4f4ef5f6e257891aa967f00))
* add ffprobe endpoint. fixed trakt id getattr on item. ([a1b23ad](https://github.com/S0lidByte/CineFlow/commit/a1b23ad69338cf48c43f9ef4fa2a0121babd026c))
* add HTTP adapter configuration for Jackett and Prowlarr scrapers to manage connection pool size ([0c8057a](https://github.com/S0lidByte/CineFlow/commit/0c8057aef45fcccd2c855a8413729b39020439db))
* add HTTP adapter configuration for Jackett and Prowlarr scrapers… ([#865](https://github.com/S0lidByte/CineFlow/issues/865)) ([0c8057a](https://github.com/S0lidByte/CineFlow/commit/0c8057aef45fcccd2c855a8413729b39020439db))
* add more parent item data ([25e6810](https://github.com/S0lidByte/CineFlow/commit/25e681055c255d50421cad762d2a3c5fae9100c3))
* add proxy_url setting for trakt ([44fb11b](https://github.com/S0lidByte/CineFlow/commit/44fb11b28a9a0782b40941f47ddaf228e2539e4e))
* add python-dotenv to load .env variables ([65a4aec](https://github.com/S0lidByte/CineFlow/commit/65a4aec275a1f7768a77ef0227d6fb402f9a8612))
* add retry policy and connection pool configuration to request utils ([1713a51](https://github.com/S0lidByte/CineFlow/commit/1713a5169805cabcc828b3f82204c05f796a9aa6))
* add strong typed response to scrape api endpoint ([44f047e](https://github.com/S0lidByte/CineFlow/commit/44f047e7e00c58628fa0669f1630b80f8bbe936e))
* add summary and operation ID to abort manual scraping session endpoint ([28be3d7](https://github.com/S0lidByte/CineFlow/commit/28be3d79f0ef3bd10b253afe94fc955900e647f5))
* add User-Agent header to torrentio request ([bb799b5](https://github.com/S0lidByte/CineFlow/commit/bb799b57fe6ddfbc5871a87f926d211898776351))
* add x-uuid header to log upload request to get a UUID paste name that's pretty much impossible to guess ([#1303](https://github.com/S0lidByte/CineFlow/issues/1303)) ([1ff97e3](https://github.com/S0lidByte/CineFlow/commit/1ff97e35062a5c82f92d0e6cfde76e84839f7ddd))
* added cleaner directory log when rebuilding symlinks ([bb85517](https://github.com/S0lidByte/CineFlow/commit/bb85517197bf10e855c1cfaa41e0d765dfd298e1))
* added default 10s max delay limit to fix hanging in RD requests ([50a1714](https://github.com/S0lidByte/CineFlow/commit/50a1714a059afa8140a6c00b01b66a5f0c6a65c7))
* added reset streams endpoint ([0f22105](https://github.com/S0lidByte/CineFlow/commit/0f221058d9689c8ddc44fd68a257bf66315f454e))
* address memory usage ([#787](https://github.com/S0lidByte/CineFlow/issues/787)) ([612964e](https://github.com/S0lidByte/CineFlow/commit/612964ee77395e99610db46febb14bd273aecc30))
* address review comments ([d2fed52](https://github.com/S0lidByte/CineFlow/commit/d2fed5209c22403d08de57a5b875ba78b1a9b67d))
* anime fix for non-anime related content ([a19e09e](https://github.com/S0lidByte/CineFlow/commit/a19e09e91ca3a31c39563f25e9d8cbc4eca98319))
* api manual scraping fixes. wip ([7fb50f8](https://github.com/S0lidByte/CineFlow/commit/7fb50f856d2395d2cbdc977a35e0a5ae152eecc0))
* **api:** properly return 404 instead of 500 when GET /items/{id} fails ([8fac650](https://github.com/S0lidByte/CineFlow/commit/8fac650ee5d1070a84bed7473899604e183691ae))
* **backend:** fix asyncio.to_thread coroutine warning in on-demand sync ([cc24cfe](https://github.com/S0lidByte/CineFlow/commit/cc24cfe5ccd0e5788445c71962621d87ee31d782))
* **backend:** implement on-demand sync and concurrency protection for season requests ([928a7e1](https://github.com/S0lidByte/CineFlow/commit/928a7e148f3ddc2f077d97b168583ae1deb3def0))
* **backend:** persist re-indexed seasons to DB and fix spurious 'Unknown item type' warning ([e7fa31f](https://github.com/S0lidByte/CineFlow/commit/e7fa31fb9160eeb7a26893af4ddbb7e8c832aa3b))
* **backend:** resolve 5 post-audit regressions ([c81e642](https://github.com/S0lidByte/CineFlow/commit/c81e642a38cdd81e9c446b74b50a4d2cbb048c11))
* **backend:** resolve 500 on /items endpoint and zilean fallback ([dcdb90b](https://github.com/S0lidByte/CineFlow/commit/dcdb90b047fa43b8be19c9e5f915dbbbc722cc64))
* **backend:** resolve stream loop, deadlocks, stream exhaustion and connection reset ([5b833c9](https://github.com/S0lidByte/CineFlow/commit/5b833c97fa3765d95dc97e2688d9d8944e0c7625))
* **backend:** rewrite on-demand sync to use direct TVDB indexer with explicit session.add for new seasons ([f60b9da](https://github.com/S0lidByte/CineFlow/commit/f60b9dacc41841d225949d365102b825d272a70e))
* **backend:** use no_autoflush to properly persist new seasons during on-demand sync ([b33c5c0](https://github.com/S0lidByte/CineFlow/commit/b33c5c0092c1a71dc34c1e27c3f9acadd20f98d3))
* **backend:** use riven global instance instead of di for IndexerService to resolve 503 error ([77f9439](https://github.com/S0lidByte/CineFlow/commit/77f943977aa9670ce4b0572b9853c4fbdb9d13b3))
* **calendar:** ensure TV show links use parent Series ID ([555ed39](https://github.com/S0lidByte/CineFlow/commit/555ed39167250baf551c241260a0a968b8acdf04))
* **calendar:** revert SQL JSON filter to Python — SeriesReleaseDecorator is not raw JSONB ([494d6b4](https://github.com/S0lidByte/CineFlow/commit/494d6b4bf2b1cd8e46239784c4e7648519ed1c7e))
* **calendar:** strip timezone from iso parsed datetimes to prevent 500 comparison error ([8681692](https://github.com/S0lidByte/CineFlow/commit/86816922c78f7d8ebb6380d0c53fd6e2620007d2))
* changed default update interval from 5m to 24h on content list services ([7074fb0](https://github.com/S0lidByte/CineFlow/commit/7074fb0e11ec16a34980bf9242bdb4cacd050760))
* check for valid symlink video types on db reinit ([c61074f](https://github.com/S0lidByte/CineFlow/commit/c61074f36a39418ac6f73fe2f7684d90115e31d3))
* check item instance before add from content services ([7aa48ed](https://github.com/S0lidByte/CineFlow/commit/7aa48ede46dc553beb424d2c9d765a293e6cc7d2))
* chunk initial symlinks on re-ingest ([#882](https://github.com/S0lidByte/CineFlow/issues/882)) ([21cd393](https://github.com/S0lidByte/CineFlow/commit/21cd393913253678f4f580330aa4e28e114fc16f))
* **cli,vfs:** fix environment variable handling and event listener invocation ([d28ae78](https://github.com/S0lidByte/CineFlow/commit/d28ae7850b9fdb0554c0b827eeacfd0acee1dbda))
* consolidate User-Agent header usage in Torrentio scraper ([83418d6](https://github.com/S0lidByte/CineFlow/commit/83418d6f8095a0c74c16f20c7598d63e5841237c))
* copy attrs down to episode as well ([0372ad5](https://github.com/S0lidByte/CineFlow/commit/0372ad5c6c35815d882a5f915d0f3fc3331aa403))
* **core:** Handle Unknown state in transition and CI PLATFORM_PAIR access ([282176e](https://github.com/S0lidByte/CineFlow/commit/282176e9160dd922d61234dac83f7a5bec49c0c3))
* correct cache usage logic in TraktAPI ([6405dd6](https://github.com/S0lidByte/CineFlow/commit/6405dd6b88e725af03e3a9d4a4737f03164a4017))
* correct Prowlarr capabilities ([#879](https://github.com/S0lidByte/CineFlow/issues/879)) ([f2636e4](https://github.com/S0lidByte/CineFlow/commit/f2636e408f66a730915cfb2f49f56e38b1faf8c9))
* correct route formatting for unblacklist_stream endpoint ([4b64e0f](https://github.com/S0lidByte/CineFlow/commit/4b64e0f1ae405504f72bac5984bb6d280bea78a9))
* correct type hint for incomplete_retries in StatsResponse ([f91ffec](https://github.com/S0lidByte/CineFlow/commit/f91ffece2a70af71967903847068642e58a4f51c))
* correct type hint for incomplete_retries in StatsResponse ([#839](https://github.com/S0lidByte/CineFlow/issues/839)) ([f91ffec](https://github.com/S0lidByte/CineFlow/commit/f91ffece2a70af71967903847068642e58a4f51c))
* data wipe when rate limited with subtitles enabled ([#1302](https://github.com/S0lidByte/CineFlow/issues/1302)) ([5b51cfe](https://github.com/S0lidByte/CineFlow/commit/5b51cfe9645f230ba86c6f4082152649868ce430))
* **db:** harden stream relation uniqueness and resolve StaleDataError ([ee7b0b2](https://github.com/S0lidByte/CineFlow/commit/ee7b0b213afe4aa34fe50a160115b06d6f808585))
* **debug:** import time for trace logs ([4791e6a](https://github.com/S0lidByte/CineFlow/commit/4791e6ab29718f33a48f081e7ec36372b3b663e7))
* delete the movie relation before deleting the mediaitem ([#788](https://github.com/S0lidByte/CineFlow/issues/788)) ([5bfe63a](https://github.com/S0lidByte/CineFlow/commit/5bfe63aa31e78d418bb5df9a962b0ff4fe467bfe))
* detecting multiple episodes in symlink library ([#862](https://github.com/S0lidByte/CineFlow/issues/862)) ([ebd11fd](https://github.com/S0lidByte/CineFlow/commit/ebd11fd7d94a7763f0869bde6ed9b545d499e14e))
* disable reindexing. wip. change get items endpoint to use id instead of imdbid. ([5123567](https://github.com/S0lidByte/CineFlow/commit/5123567d4fe9ce8ef65d4fc09fa130d19a714ef7))
* ditch RTN profiles and set 'best' profile as the new default when scraping ([4040b73](https://github.com/S0lidByte/CineFlow/commit/4040b735b0634e51f1c8a2f5d85b2a60f0cdcb9e))
* ditch show title in season dir naming. fixes [#1234](https://github.com/S0lidByte/CineFlow/issues/1234) ([fe436fc](https://github.com/S0lidByte/CineFlow/commit/fe436fc071de3aab2988c6eb29f1a6f421916a63))
* **docker:** add linux-headers to builder for ARM64 compatibility ([ca677d0](https://github.com/S0lidByte/CineFlow/commit/ca677d00956a83ffd9ec4031793cd2de85c52120))
* **docs:** remove elfhosted from readme ([5451027](https://github.com/S0lidByte/CineFlow/commit/54510272cc02490a4ffa17841713f6fde25846c7))
* downloader user info endpoint - defensive handling, no 500, full traceback in logs ([ca97d72](https://github.com/S0lidByte/CineFlow/commit/ca97d72dac5251f0f5b6df729077bc3ab10328ae))
* **downloader:** fall back to Indexed when all streams exhausted ([9ab0b8a](https://github.com/S0lidByte/CineFlow/commit/9ab0b8a107b2103722e23c8f248aeafffc956613))
* **downloader:** hotfix resolution and quality parsing bug ([dbcf7b7](https://github.com/S0lidByte/CineFlow/commit/dbcf7b7c15856bf4450361e9b921baaec154e79f))
* **downloaders:** clear blacklisted_streams when falling back to Indexed ([3f19024](https://github.com/S0lidByte/CineFlow/commit/3f19024095da8f34b0d20084969d7d476bb66890))
* **downloaders:** resolve circuit breaker cascade failure on real-debrid ([c495c0a](https://github.com/S0lidByte/CineFlow/commit/c495c0a922d63e2ce1a920b778c0c13fcb411b9f))
* duplicate item after scraping for media that isn't in the database already ([#834](https://github.com/S0lidByte/CineFlow/issues/834)) ([4d7ac8d](https://github.com/S0lidByte/CineFlow/commit/4d7ac8d62a22bf2453ed6e433f43f8ebdb969e5f))
* duplicate notifications being sent when using multiple service urls ([#1059](https://github.com/S0lidByte/CineFlow/issues/1059)) ([5408d55](https://github.com/S0lidByte/CineFlow/commit/5408d55a8c152e7ff0d61a00866b186059ab1eb4))
* enable conditional caching for Trakt API session ([#978](https://github.com/S0lidByte/CineFlow/issues/978)) ([6b295f6](https://github.com/S0lidByte/CineFlow/commit/6b295f6e4d2696dbaf13b121bd635c7df6287821))
* ensure item retrieval returns a valid result in get_item function ([2523993](https://github.com/S0lidByte/CineFlow/commit/25239939a5916f6d3d3fd3018ce58be3033f9b9d))
* ensure selected files are stored in session during manual selection ([#841](https://github.com/S0lidByte/CineFlow/issues/841)) ([86e6fd0](https://github.com/S0lidByte/CineFlow/commit/86e6fd0f1ddd5f89800d96569288a85238ba8c80))
* Environment variable handling and improve error messages ([#1249](https://github.com/S0lidByte/CineFlow/issues/1249)) ([4c5ac3b](https://github.com/S0lidByte/CineFlow/commit/4c5ac3b777b29600bf5b87baad1dc0e602ee9f97))
* files sometimes not found in mount ([02b7a81](https://github.com/S0lidByte/CineFlow/commit/02b7a81f4b6f93d06e59f06791e99e1860e3ebe9))
* fix fs dupes through alembic migration ([#1184](https://github.com/S0lidByte/CineFlow/issues/1184)) ([39bc997](https://github.com/S0lidByte/CineFlow/commit/39bc9974da3650e640036847f700cf3e5e1fd21e))
* fix incorrect attribute networks -&gt; network ([fc98477](https://github.com/S0lidByte/CineFlow/commit/fc984773b4aa8006949e79e282beba3f889f6869))
* fix state filter in items endpoint ([#791](https://github.com/S0lidByte/CineFlow/issues/791)) ([1f24e4f](https://github.com/S0lidByte/CineFlow/commit/1f24e4fe787e174a366c4e1e20f94fef263db76e))
* fixed alldebrid instantavail file processing ([#916](https://github.com/S0lidByte/CineFlow/issues/916)) ([d2a6b5b](https://github.com/S0lidByte/CineFlow/commit/d2a6b5bbf0e2c83e3f6f4899e8a367af72d05ae7))
* fixed api endpoints. tidied logging. fixed show/season not black… ([#1036](https://github.com/S0lidByte/CineFlow/issues/1036)) ([0b84cca](https://github.com/S0lidByte/CineFlow/commit/0b84ccaa7ad09a1bb178c09e8c57847b72422577))
* fixed blacklist loop on symlink failure. improved scrape on non anime show packs. ([4f29e97](https://github.com/S0lidByte/CineFlow/commit/4f29e9797ddd45f208a902b004fd781d3eb028d8))
* fixed bug on failing to lowercase during anime check ([9c0ea94](https://github.com/S0lidByte/CineFlow/commit/9c0ea94fe928ffc68417a93eb5439a2c70b05b0c))
* fixed duplicate imdb endpoint. better handling of indexing bad items during scraping ([f6595fc](https://github.com/S0lidByte/CineFlow/commit/f6595fceb5a200beb5fe09d3a46f618e40666695))
* fixed hanging on downloader. improved logging. ([#1116](https://github.com/S0lidByte/CineFlow/issues/1116)) ([422db78](https://github.com/S0lidByte/CineFlow/commit/422db783e1a3f07262601478841d9576d70cb332))
* fixed incompleted items from reinit db ([add17ed](https://github.com/S0lidByte/CineFlow/commit/add17ed5f219c2cd338501be00e7f64b71c3f7bd))
* fixed log for downloaded message ([656506f](https://github.com/S0lidByte/CineFlow/commit/656506ffba7ed34256291a31eb882dee3b5f4de6))
* fixed notadirectoryerror on re-init symlinks ([ff97b5c](https://github.com/S0lidByte/CineFlow/commit/ff97b5c4806be568f62a08fb014f035aa0a719bc))
* fixed rd downloading issue. added symlink repair api endpoint. ([0354889](https://github.com/S0lidByte/CineFlow/commit/0354889b9f5db7b64ac5e252437ef0d88f669939))
* fixed RD, TB and AD support ([f945d25](https://github.com/S0lidByte/CineFlow/commit/f945d25fe0bff83e60f6fde43c0fc27ea6314c32))
* fixed replace torrents ([8db6541](https://github.com/S0lidByte/CineFlow/commit/8db6541f5820f52ebb8550b81010e28bf9be589a))
* fixed resume button in frontend, notifications for shows, and alldebrid missing path attr bug ([7fa60f1](https://github.com/S0lidByte/CineFlow/commit/7fa60f1588797c5b28a3ce573cff31347e9cd362))
* fixed season and episode manual scrape session handling ([59f1e75](https://github.com/S0lidByte/CineFlow/commit/59f1e751f87f912bfd2fc87c647bdf2f7fd54ee7))
* fixed symlink repair. added update_ongoing and retry_library as api endpoints. ([b7c3c97](https://github.com/S0lidByte/CineFlow/commit/b7c3c970ba7ae583c1fe71d7f45fbfca81be178c))
* fixed wrongful checking of bad dirs and images when rebuilding symlink library ([8501c36](https://github.com/S0lidByte/CineFlow/commit/8501c3634ff03b75b7fcc4419db1e4908580b360))
* frontend missing buttons. updated PTT. ([31b29f7](https://github.com/S0lidByte/CineFlow/commit/31b29f7114f4ea6944332c2670afc8c0816d9da1))
* further improvements to validations ([f0f1a3b](https://github.com/S0lidByte/CineFlow/commit/f0f1a3ba17129406dd0dc4ea4e008ddfc35183e9))
* future cancellation resulted in reset, retry endpoints fialing ([#817](https://github.com/S0lidByte/CineFlow/issues/817)) ([19cedc8](https://github.com/S0lidByte/CineFlow/commit/19cedc843382acb837c9cd23ddec522d342ed9f5))
* get your shit together goldyy ([19522df](https://github.com/S0lidByte/CineFlow/commit/19522df4b967aae144895043024a86d4785eb2eb))
* handle create_item_from_imdb_id response exception ([d91dd25](https://github.com/S0lidByte/CineFlow/commit/d91dd254c08fbb410706d4fc6cb97f3691ebc67c))
* handle removal of nested media items in remove_item function ([#840](https://github.com/S0lidByte/CineFlow/issues/840)) ([2096a4e](https://github.com/S0lidByte/CineFlow/commit/2096a4e85bd613136d9dfe353cdbd7ed0d765e3f))
* harden Real-Debrid stream recovery and breaker observability ([f89fa0f](https://github.com/S0lidByte/CineFlow/commit/f89fa0f2813681bd9cb2916c40e7ed698cfb55ef))
* hotfix blacklist active stream ([8631008](https://github.com/S0lidByte/CineFlow/commit/86310082d77de6550d5277ffc21c7f0a28167502))
* im going back to bed.. ([853586f](https://github.com/S0lidByte/CineFlow/commit/853586f9c6181cfdae763bd6b19db3444499f31c))
* improve episode validation on manual scrape ([1f866d6](https://github.com/S0lidByte/CineFlow/commit/1f866d62b82383b240c8f7adb149c3e6ff17ae86))
* improve mediafusion validation on startup ([3511e6c](https://github.com/S0lidByte/CineFlow/commit/3511e6cfda6fcf6045cbf9014e1e454ae4937d73))
* improve skipping special episodes/seasons ([2d3f927](https://github.com/S0lidByte/CineFlow/commit/2d3f9274a5f4cea7bd6c8924363e6df306d8a977))
* improved episode handling on manual scraping ([#1025](https://github.com/S0lidByte/CineFlow/issues/1025)) ([a949d94](https://github.com/S0lidByte/CineFlow/commit/a949d94eed3af6308915c01596861da3b9782fcc))
* improved logging on retry_library and update_ongoing for clarity ([01554a5](https://github.com/S0lidByte/CineFlow/commit/01554a5e3b93d1f8a02b7e5630e0e358ea8fb1e0))
* improvements to calendar and stats endpoint ([#1262](https://github.com/S0lidByte/CineFlow/issues/1262)) ([ac39d08](https://github.com/S0lidByte/CineFlow/commit/ac39d08077bb60d1ec21a9f1966a77a0cea7b9ea))
* increased episode check on show/season packs from 1 to 7 ([fb24ab4](https://github.com/S0lidByte/CineFlow/commit/fb24ab4bd58c5551cd0abf3bc8f8eefbfe2766a9))
* invalid rd instant availibility call if no infohashes should be checked ([#843](https://github.com/S0lidByte/CineFlow/issues/843)) ([19cf38f](https://github.com/S0lidByte/CineFlow/commit/19cf38fe0d8fefe1de341654401d0e8801b27bb1))
* **items:** enhance media item search, filtering and sorting options ([#1227](https://github.com/S0lidByte/CineFlow/issues/1227)) ([3392e68](https://github.com/S0lidByte/CineFlow/commit/3392e68ae6e802072d0923e39b9b90f71ab68f86))
* **items:** requeue existing add requests and harden retry reset flow ([699c220](https://github.com/S0lidByte/CineFlow/commit/699c220c626482fa231642c8f47ea4078f456eb3))
* **items:** validate TVDB IDs before enqueuing, surface 404s to frontend ([a26547a](https://github.com/S0lidByte/CineFlow/commit/a26547ad8931ac2247e1c2f7ca437d02a3fd7f5f))
* jackett again - my bad ([#860](https://github.com/S0lidByte/CineFlow/issues/860)) ([703ad33](https://github.com/S0lidByte/CineFlow/commit/703ad334c06671ecf3336beaf328e8a738bf0d87))
* jellyfin updating using wrong endpoint ([07e2b84](https://github.com/S0lidByte/CineFlow/commit/07e2b8483acd48c1525030920d9f2b3c23a06766))
* listrr outputting imdbids instead of items. solves [#802](https://github.com/S0lidByte/CineFlow/issues/802) ([502e52b](https://github.com/S0lidByte/CineFlow/commit/502e52b5ecff8ac869de28654963fdfad3a2aa13))
* listrr response being treated as a dict ([#979](https://github.com/S0lidByte/CineFlow/issues/979)) ([d42fb35](https://github.com/S0lidByte/CineFlow/commit/d42fb35d873428f8e0e3bdf27e03b978f3ffc8a4))
* load dotenv before db to initialize SETTINGS_FILENAME env ([95b6140](https://github.com/S0lidByte/CineFlow/commit/95b6140001c14173633a16475aae7da97c799697))
* lower max events added to queue ([197713a](https://github.com/S0lidByte/CineFlow/commit/197713ae9da78eb1d674e313489f0a378c29d03a))
* make requests explicit. no guessing when trying to index ([0c0bf64](https://github.com/S0lidByte/CineFlow/commit/0c0bf64d060c60c2d18e2fba1eb82d129acd0d21))
* manual scraping updated for downloader rework ([346b352](https://github.com/S0lidByte/CineFlow/commit/346b352c3c6dfcf857b04d65a396ce06e1d70263))
* **mdblist:** Skips items without required IDs. ([f04f631](https://github.com/S0lidByte/CineFlow/commit/f04f63139b35e187878e4f42c775921233f448cd))
* **media:** clear blacklisted_streams when item is reset ([999a30b](https://github.com/S0lidByte/CineFlow/commit/999a30b17089b568c76192502cbb57bddcbba430))
* MediaFusion scraper. ([#850](https://github.com/S0lidByte/CineFlow/issues/850)) ([0bbde7d](https://github.com/S0lidByte/CineFlow/commit/0bbde7d3c0e817321b7603f4e5acc1ae80ca9f58))
* mediafusion sometimes throwing error when parsing response ([#844](https://github.com/S0lidByte/CineFlow/issues/844)) ([9c093ac](https://github.com/S0lidByte/CineFlow/commit/9c093ac817ba541aecc552c3e1a6170cf767d58d))
* **memory:** free httpx decoder buffers and revert thread pool to 5 ([f378bf7](https://github.com/S0lidByte/CineFlow/commit/f378bf70fbcb85f84a05acec7eff476242eb80d3))
* minor fixes post merge ([01a506f](https://github.com/S0lidByte/CineFlow/commit/01a506faabc675226d6a1412cb2cd3065e3437ca))
* minor prowlarr condition check fix ([fbb5b4c](https://github.com/S0lidByte/CineFlow/commit/fbb5b4cb709de8028f91ac82c2e8ba38af0958f8))
* minor tweaks and validation handling ([#1009](https://github.com/S0lidByte/CineFlow/issues/1009)) ([41509ba](https://github.com/S0lidByte/CineFlow/commit/41509bacfc6b712316d57dfba6529c55707c1b7f))
* misleading message when manually adding a torrent ([#822](https://github.com/S0lidByte/CineFlow/issues/822)) ([18cfa3b](https://github.com/S0lidByte/CineFlow/commit/18cfa3b441dba2dc1040157b39b228db35693118))
* missing stream for completed item. ([11379dd](https://github.com/S0lidByte/CineFlow/commit/11379dd6e863ce97139f64f422ac95f2b751f30a))
* missing update_ongoing func for api use ([05d61b5](https://github.com/S0lidByte/CineFlow/commit/05d61b5c1e0ac344455b872c1baccb94089cf594))
* more tweaks for scrapers and fine tuning. ([b25658d](https://github.com/S0lidByte/CineFlow/commit/b25658d21a43d2e0a097abf608c7a96216ed90ec))
* moved downloader proxy settings to parent instead of per debrid ([50d9d6e](https://github.com/S0lidByte/CineFlow/commit/50d9d6eb5e37912beff765f7bf753cf08486216b))
* multiple logging improvements and various other fixes ([#1015](https://github.com/S0lidByte/CineFlow/issues/1015)) ([5185dbd](https://github.com/S0lidByte/CineFlow/commit/5185dbd8ab62953c55aba2e958d098b828d56174))
* no streams found or filtered streams from adult content throws e… ([#976](https://github.com/S0lidByte/CineFlow/issues/976)) ([a18a66c](https://github.com/S0lidByte/CineFlow/commit/a18a66ce8747bd1d81e119acbc320f30d03a8557))
* no streams found or filtered streams from adult content throws error ([a18a66c](https://github.com/S0lidByte/CineFlow/commit/a18a66ce8747bd1d81e119acbc320f30d03a8557))
* notifications simplified. fixed anime type check on chinese and korean anime. ([7a98d75](https://github.com/S0lidByte/CineFlow/commit/7a98d7512fe3416de7d8d940527a1459a1fdef4f))
* optimize MediaItem serialization and implement eager loading for items API ([8902f65](https://github.com/S0lidByte/CineFlow/commit/8902f657548a0b7e36f2875febdd5f662461daa2))
* overseerr outputting items without imdbid's ([45528a9](https://github.com/S0lidByte/CineFlow/commit/45528a9ee6701190dcc7c5358b2ea22365afcd60))
* plex watchlist not returning any items ([bf34db5](https://github.com/S0lidByte/CineFlow/commit/bf34db52bc1fc184597e1c6721968d7a33a5b15c))
* prevent HTTP2 full body requests ([d2fed52](https://github.com/S0lidByte/CineFlow/commit/d2fed5209c22403d08de57a5b875ba78b1a9b67d))
* probe media urls before adding to vfs ([#1274](https://github.com/S0lidByte/CineFlow/issues/1274)) ([15a040e](https://github.com/S0lidByte/CineFlow/commit/15a040e95c70e7a91b18b895c71d39a93bab78e9))
* prowlarr tz awareness ([#1308](https://github.com/S0lidByte/CineFlow/issues/1308)) ([265bab8](https://github.com/S0lidByte/CineFlow/commit/265bab8216918fcdca32e44133d243841e5ee843))
* prowlarr using request contextmanager when there is none ([ab2b691](https://github.com/S0lidByte/CineFlow/commit/ab2b6911acb0f99469f0d3be3f26f3b0448a001a))
* **queue:** correct priority order to prevent starvation ([9ab0b8a](https://github.com/S0lidByte/CineFlow/commit/9ab0b8a107b2103722e23c8f248aeafffc956613))
* **queue:** reduce downloader monopolization and prioritize indexed items ([7907757](https://github.com/S0lidByte/CineFlow/commit/790775782a63f2af6d7e3d9c0699ccf411169d9f))
* raise instead of return on remove api endpoint ([1fb4574](https://github.com/S0lidByte/CineFlow/commit/1fb45746f39c4db2b8d029f285a5b9c7798935a6))
* re-check ongoing/unreleased items ([#880](https://github.com/S0lidByte/CineFlow/issues/880)) ([47f23fa](https://github.com/S0lidByte/CineFlow/commit/47f23fa0d78c41473445140801f5c6a6a6e076aa))
* readtimeout issue with rd, updated timeout to 25s instead of 15s. added exception handling for this as well. ([45105db](https://github.com/S0lidByte/CineFlow/commit/45105dbd70854d70c56f4ebec3d6ca6ea7ef1504))
* **realdebrid:** stop unrestrict spam when hitting fair usage limits by caching the timeout for 5 minutes and returning EACCES to OS ([07fc820](https://github.com/S0lidByte/CineFlow/commit/07fc82053bccca4b9bc19198e12cea9cefae7a9f))
* refresh dead links ([#1269](https://github.com/S0lidByte/CineFlow/issues/1269)) ([717be70](https://github.com/S0lidByte/CineFlow/commit/717be70698e0563b9d64fce1205013f08cc0cbad))
* refresh links on service unavailable ([#1335](https://github.com/S0lidByte/CineFlow/issues/1335)) ([254505c](https://github.com/S0lidByte/CineFlow/commit/254505cdee8630b1311c61cc09f90257dfd16df8))
* remove accidental cache enablement ([877ffec](https://github.com/S0lidByte/CineFlow/commit/877ffec4c9cbcd54906f9bb86a45467c2c3974c7))
* remove add to recurring on plex watchlist ([943433c](https://github.com/S0lidByte/CineFlow/commit/943433cba70dd9a3e51d7c51b4eb1e23d098345e))
* remove anime check from aiostreamms ([9bfdb89](https://github.com/S0lidByte/CineFlow/commit/9bfdb8918ec803648731b56ad9a8c2cfa27843a0))
* remove catalog configuration from Mediafusion settings and scraper ([#919](https://github.com/S0lidByte/CineFlow/issues/919)) ([fc7ed05](https://github.com/S0lidByte/CineFlow/commit/fc7ed053dbd9c39df869c61a147bfbf8890a6503))
* remove movie-episode check in calendar ([edded17](https://github.com/S0lidByte/CineFlow/commit/edded17b285f87b69109a4d8d012057c037618b8))
* remove orionoid sub check ([d2cb0d9](https://github.com/S0lidByte/CineFlow/commit/d2cb0d9baa4be3421e5c56cafdbb6d5c024ca675))
* remove poster_path from alembic migrations temporarily ([9b327a8](https://github.com/S0lidByte/CineFlow/commit/9b327a8b569c86201c2195d341d86af984964256))
* removed torbox downloader ([7513f4a](https://github.com/S0lidByte/CineFlow/commit/7513f4a44d0d2ca81a07882b4277495c52046c00))
* removed unused functions relating to resolving duplicates ([5aec8fb](https://github.com/S0lidByte/CineFlow/commit/5aec8fb036b9b549477304f46b6ff0548a72d7f7))
* reorder stream addition to item on manual scrape ([7c351cf](https://github.com/S0lidByte/CineFlow/commit/7c351cfd1770767dc112000fb7f4a397ce26000c))
* reset the scraped time when replacing magnets ([82fe92d](https://github.com/S0lidByte/CineFlow/commit/82fe92d952642408b98ea6a3f1fad51c86adffcb))
* resolve queue deadlock and stream fetch crash ([207e383](https://github.com/S0lidByte/CineFlow/commit/207e3837f0c8e117bd198bbcbe398ab2b000044d))
* resolve trakt data fetch error ([#987](https://github.com/S0lidByte/CineFlow/issues/987)) ([ffc630e](https://github.com/S0lidByte/CineFlow/commit/ffc630e9a198cb1d6eff178f35624de63c2d85ea))
* respect orm when removing items ([d6722fa](https://github.com/S0lidByte/CineFlow/commit/d6722fa41e33bcfcb9ceaac32f4be4985af40b15))
* restrict usage of comet from elfhosted instances ([77117db](https://github.com/S0lidByte/CineFlow/commit/77117db99c2c8a78fc814aac4c42e57790744500))
* restrict usage of mediafusion from elfhosted instances ([38fc68b](https://github.com/S0lidByte/CineFlow/commit/38fc68bc3bebd6d38cf56d713a94c7013d3d6929))
* retry api now resets scraped_at ([#816](https://github.com/S0lidByte/CineFlow/issues/816)) ([2676fe8](https://github.com/S0lidByte/CineFlow/commit/2676fe801fe2522b8558daaa0fbbd899c0df5dbe))
* retry scraper trigger + PlexWatchlist memory leak ([078ab18](https://github.com/S0lidByte/CineFlow/commit/078ab1803e1e181ba8b57d360f9aa355e6732bca))
* **retry:** recursively reset scraped_at/scraped_times on child seasons and episodes ([c968ed4](https://github.com/S0lidByte/CineFlow/commit/c968ed4b55bdccfa6583a30b0f2fe1417f2a7f6d))
* **retry:** reset failed_attempts and Failed state on child episodes ([22902b7](https://github.com/S0lidByte/CineFlow/commit/22902b7e718baeb2299fb886b8fbfd37259088e0))
* revert max_delay in limiter back to 0 ([dc7ef05](https://github.com/S0lidByte/CineFlow/commit/dc7ef05922ac4423ad8d0ad296af2d2366fcdcd3))
* revert trakt cache checking in api ([5778217](https://github.com/S0lidByte/CineFlow/commit/5778217f370bf1c30bb5a07b1f2bf9d48194d528))
* reverted postprocessing to patch subliminal issue ([ebc7fc9](https://github.com/S0lidByte/CineFlow/commit/ebc7fc970cea37480db51ece2c670056c2da5239))
* review comments ([d2fed52](https://github.com/S0lidByte/CineFlow/commit/d2fed5209c22403d08de57a5b875ba78b1a9b67d))
* review comments ([d2fed52](https://github.com/S0lidByte/CineFlow/commit/d2fed5209c22403d08de57a5b875ba78b1a9b67d))
* review comments ([d2fed52](https://github.com/S0lidByte/CineFlow/commit/d2fed5209c22403d08de57a5b875ba78b1a9b67d))
* rewrite prowlarr ([b13a52f](https://github.com/S0lidByte/CineFlow/commit/b13a52ff70b034bcb36d3dacdb9c78acd63fa6e3))
* **scrapers:** dynamic infohash extraction concurrency and timeout ([e464b42](https://github.com/S0lidByte/CineFlow/commit/e464b42bfcf3ffb9a262b5439bdb11587d256f49))
* season attr bug in prowlarr ([f253cd4](https://github.com/S0lidByte/CineFlow/commit/f253cd457f4777563437748877a0a8118859da23))
* serialization bug on media_metadata ([#1264](https://github.com/S0lidByte/CineFlow/issues/1264)) ([086c353](https://github.com/S0lidByte/CineFlow/commit/086c3534272c543a2e6d297cc7f2b821831ee052))
* serialize subtitles for api response ([0dd561a](https://github.com/S0lidByte/CineFlow/commit/0dd561a11880ab4cfce4b6631b385b414b953f93))
* service endpoint response for downloaders ([#782](https://github.com/S0lidByte/CineFlow/issues/782)) ([f2020ed](https://github.com/S0lidByte/CineFlow/commit/f2020ed8c0007e125871329e5cd3e821a9522494))
* **settings:** prevent service reinit when Trakt OAuth tokens are refreshed ([ec9f681](https://github.com/S0lidByte/CineFlow/commit/ec9f681e21c49b9940292b40ebf2bbed05883e47))
* show completed items in calendar ([c3829ec](https://github.com/S0lidByte/CineFlow/commit/c3829eca9ed17306daf43d5944382098a2df677f))
* simplify iteration over service sub-services ([aaad909](https://github.com/S0lidByte/CineFlow/commit/aaad909b1c09d1aec52585323b5e5fe832d21eff))
* skip unindexable items when resetting db ([98cb2c1](https://github.com/S0lidByte/CineFlow/commit/98cb2c12acc40fd2f2c12f79af247f89aa5638fa))
* state filter in items endpoint ([1f24e4f](https://github.com/S0lidByte/CineFlow/commit/1f24e4fe787e174a366c4e1e20f94fef263db76e))
* **streaming:** handle Real-Debrid fair usage limit gracefully ([e3daba0](https://github.com/S0lidByte/CineFlow/commit/e3daba0286bf213e7df724a5e7db57fdd6aeca61))
* subtitles not initializing ([78a512a](https://github.com/S0lidByte/CineFlow/commit/78a512a079fca05daebf5f00b0aebfc975ec2fb9))
* swapped to use trakt indexer directly on reindex route ([315fc29](https://github.com/S0lidByte/CineFlow/commit/315fc29461a435dd4710657ecd1231bf0da8b2bf))
* switch scrape endpoint to list input ([9ef5751](https://github.com/S0lidByte/CineFlow/commit/9ef5751e3caa2022eeb0400de4ee80069e55abbd))
* switch to tvdb/tmdb in orionoid scraping ([50329e1](https://github.com/S0lidByte/CineFlow/commit/50329e175bcf9bae161c1cbdf95fe5015fb1dac9))
* symlink repair error due to missing import ([c01bbff](https://github.com/S0lidByte/CineFlow/commit/c01bbffcb9e7f1381f09070b3efab87e125b6cc7))
* temporarily use fixed plexapi dependency from fork ([#1135](https://github.com/S0lidByte/CineFlow/issues/1135)) ([e1fcb49](https://github.com/S0lidByte/CineFlow/commit/e1fcb495f1e38c73c043c2416f932b834e391936))
* tidy error log for torrentio outages ([91bfd58](https://github.com/S0lidByte/CineFlow/commit/91bfd582a4ebfe318fb1e58f4ba511d6b04798a1))
* Torbox Removal ([#971](https://github.com/S0lidByte/CineFlow/issues/971)) ([5d49499](https://github.com/S0lidByte/CineFlow/commit/5d49499ddfc2582945048f1444a3d3445bb58cef))
* **trakt:** replace assert item.show/movie with graceful None check to handle optional collection fields ([20f7a83](https://github.com/S0lidByte/CineFlow/commit/20f7a8331be935d158f7b16cee1758d1127b9129))
* **trakt:** set GetCollection200Response model fields to Optional to fix pydantic validation parser errors ([d032cd2](https://github.com/S0lidByte/CineFlow/commit/d032cd218460d23251d57da2ceffecb9ee3849b8))
* trigger release-please to re-evaluate backend after stale branch reset ([3666d61](https://github.com/S0lidByte/CineFlow/commit/3666d615db3a1de48b6c0fa46897f022e1793d82))
* trigger release-please to update pull request ([e0d970c](https://github.com/S0lidByte/CineFlow/commit/e0d970ccb0c6efe7973041d0958aca7259c9887a))
* typo in mediaitem attr ([0a67c6b](https://github.com/S0lidByte/CineFlow/commit/0a67c6b96fc18aac7080e36265a8022a15f4bb16))
* update .env names and fix SKIP_TRAKT_CACHE ([#1001](https://github.com/S0lidByte/CineFlow/issues/1001)) ([3504754](https://github.com/S0lidByte/CineFlow/commit/3504754f40b9dbeb923bd160ff1148707846ebd9))
* update all library possibilites, omit defaults in settings and add types for rules, add readme section ([fc98477](https://github.com/S0lidByte/CineFlow/commit/fc984773b4aa8006949e79e282beba3f889f6869))
* update comet scraper ([9163c43](https://github.com/S0lidByte/CineFlow/commit/9163c43a98c080898623d7f1b26acac890ad7046))
* update instance availability logic for the scrape endpoint ([#1023](https://github.com/S0lidByte/CineFlow/issues/1023)) ([486bbff](https://github.com/S0lidByte/CineFlow/commit/486bbfffdfbb5f3afc3196af56019c8eee681655))
* update instance availibility logic for the scrape endpoint ([486bbff](https://github.com/S0lidByte/CineFlow/commit/486bbfffdfbb5f3afc3196af56019c8eee681655))
* update ListrrAPI validate method to use correct path ([#906](https://github.com/S0lidByte/CineFlow/issues/906)) ([7659a37](https://github.com/S0lidByte/CineFlow/commit/7659a37d30704b46107b6441e7a40f386ec82101))
* update parsett from 1.6.7 to 1.6.11 (latest) ([e8e16cb](https://github.com/S0lidByte/CineFlow/commit/e8e16cbeb415a867ef08eea047cda4d34cc885e7))
* update state filtering logic to allow 'All' as a valid state ([#870](https://github.com/S0lidByte/CineFlow/issues/870)) ([4430d2d](https://github.com/S0lidByte/CineFlow/commit/4430d2daf682f26b9141a3130fa869524840a2d9))
* updated calendar endpoint ([dd6ccbc](https://github.com/S0lidByte/CineFlow/commit/dd6ccbc884dcdc78a873d68d7945328303428bb9))
* updated mediafusion and tweaked scrape func to be cleaner ([73c0bcc](https://github.com/S0lidByte/CineFlow/commit/73c0bcc91eb99c4825764775e986057951c713ae))
* updated parsett to 1.6.2. made cached status false by default in api ([b9ae02e](https://github.com/S0lidByte/CineFlow/commit/b9ae02e0cd9072691e1fd7eba8413fd54f359b85))
* updated sample handling for allowed video files ([8a5e849](https://github.com/S0lidByte/CineFlow/commit/8a5e849aca371c28c418270bdbb863770389f2b7))
* updated torbox scraper to use api key. refactored scrapers slightly. added more logging to scrapers. ([afdb9f6](https://github.com/S0lidByte/CineFlow/commit/afdb9f6f202690dae9b04e7d2c8ce5e078b94d0c))
* **updater:** after refactor updater keys went missing ([27cacf4](https://github.com/S0lidByte/CineFlow/commit/27cacf43c5b232ac12a65662d9cb0448fbb47d9a))
* **updater:** incorrect logic in updater after refactor ([fe832aa](https://github.com/S0lidByte/CineFlow/commit/fe832aa2f5d0695b660fef9a43fce6c5f5dba796))
* use temp request handler on fetching indexers ([343bc55](https://github.com/S0lidByte/CineFlow/commit/343bc553439188aeaa2bbb3de136c5dd30487a76))
* various bug fixes ([#1193](https://github.com/S0lidByte/CineFlow/issues/1193)) ([edb502e](https://github.com/S0lidByte/CineFlow/commit/edb502ec5bf4304a908f3897d3e7b611d0a816f1))
* various fixes. improved scraping and downloading. ([#1024](https://github.com/S0lidByte/CineFlow/issues/1024)) ([ba57f75](https://github.com/S0lidByte/CineFlow/commit/ba57f75bee691e25cd37bd78e918703fd75094ae))
* **vfs:** clean up duplicate FUSE mount in entrypoint ([a351971](https://github.com/S0lidByte/CineFlow/commit/a3519714034a3e42aeae1e9a0251f78de7e2832f))
* **vfs:** handle fair usage limit without terminating stream ([c319030](https://github.com/S0lidByte/CineFlow/commit/c3190305667dc6631055f082d52c25c27af5d269))
* **vfs:** re-initialize Trio primitives on FUSE loop restart to prevent AssertionError ([71c6a31](https://github.com/S0lidByte/CineFlow/commit/71c6a31507e03e1e7c82a6932437c8d071915fcc))
* **vfs:** resolve fair usage loop by persisting unrestricted URLs immediately and properly refreshing on 401/403 ([4eb0f36](https://github.com/S0lidByte/CineFlow/commit/4eb0f36faac6a5345a3de4bc0daa92d2e8418f63))
* **vfs:** resolve playback failures by fixing duplicate mounts and robust link validation ([fe1e4fa](https://github.com/S0lidByte/CineFlow/commit/fe1e4fa973dad292eb21d3f673b9361e292d6df4))
* **vfs:** resolve subtitle caching, dead-link retries, and TOCTOU races ([da8a025](https://github.com/S0lidByte/CineFlow/commit/da8a025c8bf322d625cb2fa290a6374bb0ce5d07))
* **vfs:** resolve SyntaxError by avoiding return inside except* block ([833e5dc](https://github.com/S0lidByte/CineFlow/commit/833e5dc05ffb9efe983b5340a1a1c715b687f43d))
* wrong attr in prowlar scraper ([b23339a](https://github.com/S0lidByte/CineFlow/commit/b23339a3a862ed0392437ff0823b501be77bb449))
* wrong headers attr and added orionoid sub check ([91d3f7d](https://github.com/S0lidByte/CineFlow/commit/91d3f7d87c56a2cb4cb6898b57c480d1b4df94e9))


### Performance Improvements

* **calendar:** V6 optimizations — bounded JSON query, set-based dedup, tmdb_id fallback ([ccb529f](https://github.com/S0lidByte/CineFlow/commit/ccb529f3c88814bf5376dc0f7d790947ec9f41f5))
* **downloader:** increase thread pool to 10 and limit to 1 stream per run ([94d9357](https://github.com/S0lidByte/CineFlow/commit/94d935799757d35e7406f9853f755de440fbf9d3))
* **prowlarr:** increase per-URL infohash timeout to 20s for slow Prowlarr proxies ([027288d](https://github.com/S0lidByte/CineFlow/commit/027288d5190698547fc2fc8ee41627ecbad8964f))
* **prowlarr:** reuse infohash session and add per-URL timeout ([84a113d](https://github.com/S0lidByte/CineFlow/commit/84a113d3af5fd017c84ffd3aecc09d1bd6f8f90d))
* **prowlarr:** skip infohash URL fetch for non-video file extensions ([e0020c9](https://github.com/S0lidByte/CineFlow/commit/e0020c9d056a2c9235c21c8601dc68c5281a71fc))
* **scraping:** no more pesky imdb-only service roundup on every scrape ([#1197](https://github.com/S0lidByte/CineFlow/issues/1197)) ([3a0a9a7](https://github.com/S0lidByte/CineFlow/commit/3a0a9a76e448ced989331cb371486ff5cd313d44))
* **vfs:** implement in-memory tree architecture with cached metadata ([fc98477](https://github.com/S0lidByte/CineFlow/commit/fc984773b4aa8006949e79e282beba3f889f6869))


### Documentation

* remove duplicate service from readme ([8a9942a](https://github.com/S0lidByte/CineFlow/commit/8a9942a20039281b00b2ddb261f75a543af13ac9))


### Miscellaneous Chores

* configure release please filtering and ci fixes ([68b8515](https://github.com/S0lidByte/CineFlow/commit/68b8515f2698e7803ef3f8f511a719cf68441f60))
* **migrations:** consolidate dev migrations into single destructive migration ([30c6d97](https://github.com/S0lidByte/CineFlow/commit/30c6d97330810308958951f3cf0810a790757fe9))
* release 0.21.0 ([c9cc836](https://github.com/S0lidByte/CineFlow/commit/c9cc836b5033396175e960ee8f93ab78bfc8e453))
* release 1.2.1 ([94ef103](https://github.com/S0lidByte/CineFlow/commit/94ef1031b7d0d908f5d957d387ee29d024b5f003))


### Code Refactoring

* **db:** flip MediaItem-FilesystemEntry relationship and add automatic cleanup ([a94785b](https://github.com/S0lidByte/CineFlow/commit/a94785be1cf5b21646caab8e8f46856bcfc648a6))

## [1.7.2](https://github.com/S0lidByte/CineFlow/compare/v1.7.1...v1.7.2) (2026-03-07)


### Bug Fixes

* **db:** harden stream relation uniqueness and resolve StaleDataError ([ee7b0b2](https://github.com/S0lidByte/CineFlow/commit/ee7b0b213afe4aa34fe50a160115b06d6f808585))
* **items:** requeue existing add requests and harden retry reset flow ([699c220](https://github.com/S0lidByte/CineFlow/commit/699c220c626482fa231642c8f47ea4078f456eb3))
* **queue:** reduce downloader monopolization and prioritize indexed items ([7907757](https://github.com/S0lidByte/CineFlow/commit/790775782a63f2af6d7e3d9c0699ccf411169d9f))
* **vfs:** resolve playback failures by fixing duplicate mounts and robust link validation ([fe1e4fa](https://github.com/S0lidByte/CineFlow/commit/fe1e4fa973dad292eb21d3f673b9361e292d6df4))

## [1.7.1](https://github.com/S0lidByte/CineFlow/compare/v1.7.0...v1.7.1) (2026-03-07)


### Bug Fixes

* **db:** harden stream relation uniqueness and resolve StaleDataError ([ee7b0b2](https://github.com/S0lidByte/CineFlow/commit/ee7b0b213afe4aa34fe50a160115b06d6f808585))
* **items:** requeue existing add requests and harden retry reset flow ([699c220](https://github.com/S0lidByte/CineFlow/commit/699c220c626482fa231642c8f47ea4078f456eb3))
* **queue:** reduce downloader monopolization and prioritize indexed items ([7907757](https://github.com/S0lidByte/CineFlow/commit/790775782a63f2af6d7e3d9c0699ccf411169d9f))
* **vfs:** resolve playback failures by fixing duplicate mounts and robust link validation ([fe1e4fa](https://github.com/S0lidByte/CineFlow/commit/fe1e4fa973dad292eb21d3f673b9361e292d6df4))

## [1.7.0](https://github.com/S0lidByte/CineFlow/compare/v1.6.0...v1.7.0) (2026-03-06)


### Features

* **settings:** preserve field descriptions in JSON schema and enable live-coding volume mapping ([3578f45](https://github.com/S0lidByte/CineFlow/commit/3578f45de6c32043b8cc22eaf120a212c0a01874))


### Bug Fixes

* **backend:** resolve stream loop, deadlocks, stream exhaustion and connection reset ([5b833c9](https://github.com/S0lidByte/CineFlow/commit/5b833c97fa3765d95dc97e2688d9d8944e0c7625))
* **downloaders:** clear blacklisted_streams when falling back to Indexed ([3f19024](https://github.com/S0lidByte/CineFlow/commit/3f19024095da8f34b0d20084969d7d476bb66890))
* **downloaders:** resolve circuit breaker cascade failure on real-debrid ([c495c0a](https://github.com/S0lidByte/CineFlow/commit/c495c0a922d63e2ce1a920b778c0c13fcb411b9f))
* **media:** clear blacklisted_streams when item is reset ([999a30b](https://github.com/S0lidByte/CineFlow/commit/999a30b17089b568c76192502cbb57bddcbba430))
* **realdebrid:** stop unrestrict spam when hitting fair usage limits by caching the timeout for 5 minutes and returning EACCES to OS ([07fc820](https://github.com/S0lidByte/CineFlow/commit/07fc82053bccca4b9bc19198e12cea9cefae7a9f))
* **scrapers:** dynamic infohash extraction concurrency and timeout ([e464b42](https://github.com/S0lidByte/CineFlow/commit/e464b42bfcf3ffb9a262b5439bdb11587d256f49))
* **settings:** prevent service reinit when Trakt OAuth tokens are refreshed ([ec9f681](https://github.com/S0lidByte/CineFlow/commit/ec9f681e21c49b9940292b40ebf2bbed05883e47))
* **streaming:** handle Real-Debrid fair usage limit gracefully ([e3daba0](https://github.com/S0lidByte/CineFlow/commit/e3daba0286bf213e7df724a5e7db57fdd6aeca61))
* **trakt:** replace assert item.show/movie with graceful None check to handle optional collection fields ([20f7a83](https://github.com/S0lidByte/CineFlow/commit/20f7a8331be935d158f7b16cee1758d1127b9129))
* **trakt:** set GetCollection200Response model fields to Optional to fix pydantic validation parser errors ([d032cd2](https://github.com/S0lidByte/CineFlow/commit/d032cd218460d23251d57da2ceffecb9ee3849b8))
* **vfs:** handle fair usage limit without terminating stream ([c319030](https://github.com/S0lidByte/CineFlow/commit/c3190305667dc6631055f082d52c25c27af5d269))
* **vfs:** re-initialize Trio primitives on FUSE loop restart to prevent AssertionError ([71c6a31](https://github.com/S0lidByte/CineFlow/commit/71c6a31507e03e1e7c82a6932437c8d071915fcc))
* **vfs:** resolve fair usage loop by persisting unrestricted URLs immediately and properly refreshing on 401/403 ([4eb0f36](https://github.com/S0lidByte/CineFlow/commit/4eb0f36faac6a5345a3de4bc0daa92d2e8418f63))
* **vfs:** resolve SyntaxError by avoiding return inside except* block ([833e5dc](https://github.com/S0lidByte/CineFlow/commit/833e5dc05ffb9efe983b5340a1a1c715b687f43d))


### Performance Improvements

* **prowlarr:** increase per-URL infohash timeout to 20s for slow Prowlarr proxies ([027288d](https://github.com/S0lidByte/CineFlow/commit/027288d5190698547fc2fc8ee41627ecbad8964f))
* **prowlarr:** reuse infohash session and add per-URL timeout ([84a113d](https://github.com/S0lidByte/CineFlow/commit/84a113d3af5fd017c84ffd3aecc09d1bd6f8f90d))
* **prowlarr:** skip infohash URL fetch for non-video file extensions ([e0020c9](https://github.com/S0lidByte/CineFlow/commit/e0020c9d056a2c9235c21c8601dc68c5281a71fc))

## [1.6.0](https://github.com/S0lidByte/triven/compare/v1.5.0...v1.6.0) (2026-03-03)


### Features

* enhance release-please observability in backend ([335c732](https://github.com/S0lidByte/triven/commit/335c73296645c385244b1cb511572a0546e54678))
* trigger release-please with real file changes in backend ([456daf4](https://github.com/S0lidByte/triven/commit/456daf48dfd2cef526e5fdbce39a88cccd244393))


### Bug Fixes

* **backend:** fix asyncio.to_thread coroutine warning in on-demand sync ([cc24cfe](https://github.com/S0lidByte/triven/commit/cc24cfe5ccd0e5788445c71962621d87ee31d782))
* **backend:** implement on-demand sync and concurrency protection for season requests ([928a7e1](https://github.com/S0lidByte/triven/commit/928a7e148f3ddc2f077d97b168583ae1deb3def0))
* **backend:** persist re-indexed seasons to DB and fix spurious 'Unknown item type' warning ([e7fa31f](https://github.com/S0lidByte/triven/commit/e7fa31fb9160eeb7a26893af4ddbb7e8c832aa3b))
* **backend:** rewrite on-demand sync to use direct TVDB indexer with explicit session.add for new seasons ([f60b9da](https://github.com/S0lidByte/triven/commit/f60b9dacc41841d225949d365102b825d272a70e))
* **backend:** use no_autoflush to properly persist new seasons during on-demand sync ([b33c5c0](https://github.com/S0lidByte/triven/commit/b33c5c0092c1a71dc34c1e27c3f9acadd20f98d3))
* **backend:** use riven global instance instead of di for IndexerService to resolve 503 error ([77f9439](https://github.com/S0lidByte/triven/commit/77f943977aa9670ce4b0572b9853c4fbdb9d13b3))
* **calendar:** ensure TV show links use parent Series ID ([555ed39](https://github.com/S0lidByte/triven/commit/555ed39167250baf551c241260a0a968b8acdf04))
* harden Real-Debrid stream recovery and breaker observability ([f89fa0f](https://github.com/S0lidByte/triven/commit/f89fa0f2813681bd9cb2916c40e7ed698cfb55ef))
* optimize MediaItem serialization and implement eager loading for items API ([8902f65](https://github.com/S0lidByte/triven/commit/8902f657548a0b7e36f2875febdd5f662461daa2))
* trigger release-please to re-evaluate backend after stale branch reset ([3666d61](https://github.com/S0lidByte/triven/commit/3666d615db3a1de48b6c0fa46897f022e1793d82))
* trigger release-please to update pull request ([e0d970c](https://github.com/S0lidByte/triven/commit/e0d970ccb0c6efe7973041d0958aca7259c9887a))

## [1.5.0](https://github.com/S0lidByte/triven/compare/v1.4.9...v1.5.0) (2026-03-01)


### Features

* break version loop and sync to 1.5.0

## [1.4.6](https://github.com/S0lidByte/triven/compare/v1.4.5...v1.4.6) (2026-03-01)


### Bug Fixes

* downloader user info endpoint - defensive handling, no 500, full traceback in logs ([ca97d72](https://github.com/S0lidByte/triven/commit/ca97d72dac5251f0f5b6df729077bc3ab10328ae))

## [1.4.5](https://github.com/S0lidByte/triven/compare/v1.4.4...v1.4.5) — Triven fork (current)

Current Triven fork release. Only commits after this version will appear in future release notes.

---
*Changelog entries below are from upstream riven (pre-fork).*

---

### ⚠ BREAKING CHANGES

* **db:** Database schema change requires migration or fresh database
* introduce rivenvfs, get rid of that pesky rclone mount and symlinks
* seperate from trakt to tvdb and tmdb indexers
* Torbox Removal ([#971](https://github.com/S0lidByte/triven/issues/971))

### Features

* Add 6th retry attempt to symlinker ([#926](https://github.com/S0lidByte/triven/issues/926)) ([6d43d7f](https://github.com/S0lidByte/triven/commit/6d43d7f34bacb82ad8e2cca08f6ab15c6b3a2e2c))
* add aiostreams scraper and fix mediafusion scraper & update schemas ([#1340](https://github.com/S0lidByte/triven/issues/1340)) ([e221e50](https://github.com/S0lidByte/triven/commit/e221e5033e09355af6867f1f59cc0d39706d39f5))
* add custom title and IMDB ID parameters to scrape endpoints ([#1319](https://github.com/S0lidByte/triven/issues/1319)) ([ca03d85](https://github.com/S0lidByte/triven/commit/ca03d8529b4ff76619a1190ce4375a42d6d84e53))
* add debug and db related endpoints ([#1321](https://github.com/S0lidByte/triven/issues/1321)) ([3c7e26d](https://github.com/S0lidByte/triven/commit/3c7e26d899d02f737bf05b9b1c010b083db89764))
* Add debugpy as optional to entrypoint script if DEBUG env variable is set to anything. ([24904fc](https://github.com/S0lidByte/triven/commit/24904fcc27ccba96dfa13245f8eb3add096b36dd))
* add denied reasoning when trashing torrents and added adult parsing ([#888](https://github.com/S0lidByte/triven/issues/888)) ([d3b5293](https://github.com/S0lidByte/triven/commit/d3b5293dfdb07c7466ff77f7dba16754fbfa7d79))
* add extended websocket support ([#1007](https://github.com/S0lidByte/triven/issues/1007)) ([16ac0e4](https://github.com/S0lidByte/triven/commit/16ac0e482b3f64edca4f02e9bd224c90c9c255ec))
* add handling of aliases for movies/shows via Trakt ([#1248](https://github.com/S0lidByte/triven/issues/1248)) ([dc76e51](https://github.com/S0lidByte/triven/commit/dc76e51d1a5de76af73a9ac22f066f67e6727b3e))
* add HLS streaming ([895a0b5](https://github.com/S0lidByte/triven/commit/895a0b5f7515d6713f599419be6b7725581e7d5e))
* add jellyfin & emby support. ([b600b6c](https://github.com/S0lidByte/triven/commit/b600b6ccb0cd50ad15e7a36465151793c766270e))
* add jellyfin & emby support. ([375302e](https://github.com/S0lidByte/triven/commit/375302ea761b157178de4383fb6ad9a61e07f1d6))
* add magnets for use in frontend ([7fc5b1b](https://github.com/S0lidByte/triven/commit/7fc5b1b9be4b662a7ac3c2056cedab80e675a447))
* add manual scrape endpoint. fixed mdblist empty list issue. other small tweaks. ([57f23d6](https://github.com/S0lidByte/triven/commit/57f23d63ffeb575b32d6fe050fa72ea1ca21cc85))
* add manual torrent adding ([#785](https://github.com/S0lidByte/triven/issues/785)) ([acb22ce](https://github.com/S0lidByte/triven/commit/acb22ce9bb54a09a542e1a587181eb731700243e))
* Add Most Wanted items from Trakt ([#777](https://github.com/S0lidByte/triven/issues/777)) ([325df42](https://github.com/S0lidByte/triven/commit/325df42989e8d6d841ab625284c54d78b9dc02d1))
* add pause and failed states. fixed mediafusion. added more logging to parsing. ([#977](https://github.com/S0lidByte/triven/issues/977)) ([2dc1498](https://github.com/S0lidByte/triven/commit/2dc14984dc467d5c800fc7060cf97163441e5d90))
* add poster path to MediaItem ([#1225](https://github.com/S0lidByte/triven/issues/1225)) ([3f6d383](https://github.com/S0lidByte/triven/commit/3f6d3830a3e4748ebca1ad6c1623e9abbb0ea78c))
* add proxy_url to torrentio ([#994](https://github.com/S0lidByte/triven/issues/994)) ([d1ad6fd](https://github.com/S0lidByte/triven/commit/d1ad6fdab429ac24ddf8d309e33a5696e88bd9ac))
* add rate limiting tests and update dependencies ([#857](https://github.com/S0lidByte/triven/issues/857)) ([27c8534](https://github.com/S0lidByte/triven/commit/27c8534f3084404f80e6bf8fc01b1be0b9d98ad8))
* add reindexing of movie/shows in unreleased or ongoing state ([139d936](https://github.com/S0lidByte/triven/commit/139d936442de4d5a37e32fb482beb2e65557464c))
* add retry policy and connection pool configuration to request utils ([#864](https://github.com/S0lidByte/triven/issues/864)) ([1713a51](https://github.com/S0lidByte/triven/commit/1713a5169805cabcc828b3f82204c05f796a9aa6))
* add RIVEN_SETTINGS_FILENAME env ([#993](https://github.com/S0lidByte/triven/issues/993)) ([2eb98ca](https://github.com/S0lidByte/triven/commit/2eb98cad97190650fddd8cfb54ff4353641312f2))
* Add SSE event publishing for completed media items ([582778e](https://github.com/S0lidByte/triven/commit/582778ed507419314bafb8daa543acc48b273161))
* add state to calendar items ([5413261](https://github.com/S0lidByte/triven/commit/5413261efdc7a8c2d32c9824382345d6e83fb138))
* Add TorBox downloader to Riven ([#1074](https://github.com/S0lidByte/triven/issues/1074)) ([9875109](https://github.com/S0lidByte/triven/commit/9875109e25c3c67cc3cdcd2cd450547dce365854))
* add TRAKT_API_CLIENT_ID env to override the default trakt client id used by trakt indexer ([7fd087f](https://github.com/S0lidByte/triven/commit/7fd087f7b46cde4b6542f1d57ca394a1b4bf28ca))
* added magnet handling for use in frontend ([40636dc](https://github.com/S0lidByte/triven/commit/40636dc35e5545ee5c3669145f40f1915c36b212))
* added upload logs endpoint to be used by frontend ([3ad6cae](https://github.com/S0lidByte/triven/commit/3ad6caeb6b0299cf60314ca2f87a76e30eba57be))
* alldebrid provider, remove dead code etc... ([2002e85](https://github.com/S0lidByte/triven/commit/2002e85dbe2c193a64d36154d33f7578fbb690ff))
* **api:** added reindex api route to manually reindex items ([ed80503](https://github.com/S0lidByte/triven/commit/ed80503d106e510966040915742e16dfeb7603e7))
* auth bearer authentication ([0de32fd](https://github.com/S0lidByte/triven/commit/0de32fd9e7255c8c91aae4cecb428cabe180aea9))
* **backend:** implement comprehensive audit fixes for performance and stability ([ded391c](https://github.com/S0lidByte/triven/commit/ded391ca90a4ad623bb9e653497f624b8b54ef42))
* **calendar:** overhaul calendar api bounds, add deduplication guard and ui tweaks ([b5d95ac](https://github.com/S0lidByte/triven/commit/b5d95acea790c2aa51b5acfd1c4a40a925f32b7a))
* custom naming, standardize media metadata ([#1243](https://github.com/S0lidByte/triven/issues/1243)) ([d18a318](https://github.com/S0lidByte/triven/commit/d18a318959549f3333ec6d881cf76eb797c9e20e))
* database migrations, so long db resets ([#858](https://github.com/S0lidByte/triven/issues/858)) ([14e818f](https://github.com/S0lidByte/triven/commit/14e818f1b84870ce7cd0af62319685a62cc32c1a))
* debrid-link downloader support ([b9ec1ee](https://github.com/S0lidByte/triven/commit/b9ec1eedf06285d7a46b6cc563724b2d5c98345a))
* enhance session management and event processing ([#842](https://github.com/S0lidByte/triven/issues/842)) ([13aa94e](https://github.com/S0lidByte/triven/commit/13aa94e5587661770d385d634fa1a3cef9b0d882))
* filesize filter ([d2f8374](https://github.com/S0lidByte/triven/commit/d2f8374ae95fc763842750a67d1d9b9f3c545a8d))
* fix ffmpeg shell injection and bump starlette ([a89bc78](https://github.com/S0lidByte/triven/commit/a89bc7803662ad6b0985908c294796ccd677ac20))
* force asyncio backend detection in HTTP clients using sniffio to prevent conflicts with other async libraries ([#1330](https://github.com/S0lidByte/triven/issues/1330)) ([2aeae95](https://github.com/S0lidByte/triven/commit/2aeae9504a06e81a6850db63c680f7770d2fd3ba))
* implement filesize validation for movies and episodes ([#869](https://github.com/S0lidByte/triven/issues/869)) ([d1041db](https://github.com/S0lidByte/triven/commit/d1041db78c295873f8f5cf572d9f296704c85506))
* implement proper ratelimiting for services ([0b8b3e7](https://github.com/S0lidByte/triven/commit/0b8b3e72eaef37b00f7208c80158d5e63a9ebebd))
* include IMDb, TMDb, and TVDb IDs in state change notifications to make correlation with frontend item possible ([ba0b345](https://github.com/S0lidByte/triven/commit/ba0b3451b0b738a7dbd84859bbd7290b678c0346))
* integrate dependency injection with kink library ([#859](https://github.com/S0lidByte/triven/issues/859)) ([ed5fb2c](https://github.com/S0lidByte/triven/commit/ed5fb2cb1a33ad00fa332c11bbbcd67017fe9695))
* introduce rivenvfs, get rid of that pesky rclone mount and symlinks ([722c7c4](https://github.com/S0lidByte/triven/commit/722c7c475380e57b7dc8f2bc5961cff4f61ab394))
* log all ranking denied reasons on trace for better debugging ([#1329](https://github.com/S0lidByte/triven/issues/1329)) ([f4bb33a](https://github.com/S0lidByte/triven/commit/f4bb33a43f9000e9fbaaefd18533aa4fac17cde0))
* **logging:** Adds user-configurable logging settings (enable/disable file logging, retention hours, rotation size MB, optional compression) in app settings. ([2001362](https://github.com/S0lidByte/triven/commit/20013620153276d910333e7bd736c65672ffee9e))
* manual scraping ([#1288](https://github.com/S0lidByte/triven/issues/1288)) ([1a47d92](https://github.com/S0lidByte/triven/commit/1a47d926ba599465bee9754fb16341805fd8a120))
* Media is now ffprobed after completion for more accurate metadata ([edb502e](https://github.com/S0lidByte/triven/commit/edb502ec5bf4304a908f3897d3e7b611d0a816f1))
* new file streaming endpoint ([#1304](https://github.com/S0lidByte/triven/issues/1304)) ([2542806](https://github.com/S0lidByte/triven/commit/2542806271d7c4ca3967d87c2fa034447107925a))
* requests second pass ([#848](https://github.com/S0lidByte/triven/issues/848)) ([d41c2ff](https://github.com/S0lidByte/triven/commit/d41c2ff33cc1e88325da6c8f9e10c24199eeb291))
* schedule new releases and reindex on time ([#1209](https://github.com/S0lidByte/triven/issues/1209)) ([b4123b7](https://github.com/S0lidByte/triven/commit/b4123b702e59fe023949c689f41169f8eb16875d))
* **scrapers:** enhance and unify infohash extraction logic ([1fe201a](https://github.com/S0lidByte/triven/commit/1fe201a876a4c79034b48ece10bbc9e33ad6e2e5))
* **scrapers:** parallel infohash fetching on prowlarr/jackett ([#1241](https://github.com/S0lidByte/triven/issues/1241)) ([7b81d9a](https://github.com/S0lidByte/triven/commit/7b81d9a7117fa6955a2fdbfb565ec16ed4bd4ee5))
* seperate from trakt to tvdb and tmdb indexers ([7e7dcc5](https://github.com/S0lidByte/triven/commit/7e7dcc59aabc90567b6135ce15827b483293bcd8))
* set the media type when performing search ([#1110](https://github.com/S0lidByte/triven/issues/1110)) ([16ada64](https://github.com/S0lidByte/triven/commit/16ada643305024ac3e1b3b7f8defc1faef6aa77e))
* settings api improvement ([#1333](https://github.com/S0lidByte/triven/issues/1333)) ([f777d05](https://github.com/S0lidByte/triven/commit/f777d055cf01fa756a6aedbb632893d36212dd94))
* stream management endpoints ([d75149e](https://github.com/S0lidByte/triven/commit/d75149eb5b246bf7312ddb3d3fac85417e2cb215))
* switch to streaming over chunking ([#1217](https://github.com/S0lidByte/triven/issues/1217)) ([77c8e9d](https://github.com/S0lidByte/triven/commit/77c8e9d49ebb4b5fb2cf48cee7c852ad7dfe5b1b))
* Types for the FastAPI API and API refactor ([#748](https://github.com/S0lidByte/triven/issues/748)) ([9eec02d](https://github.com/S0lidByte/triven/commit/9eec02dd65ace8598edc8822f1c1d69c5a5b1537))
* we now server sse via /stream ([efbc471](https://github.com/S0lidByte/triven/commit/efbc471e4f4429c098df2a601b3f3c42b98afbb7))


### Bug Fixes

* /remove vfs entries recursively ([391c5ef](https://github.com/S0lidByte/triven/commit/391c5ef7573f9d35bc6438ce648d2bc58d70bc11))
* add alldebrid as option in mediafusion ([42829a2](https://github.com/S0lidByte/triven/commit/42829a2e245169443187ca581bf2dce190f1c7c9))
* add cache status on manual scrape (revert) ([26b85d8](https://github.com/S0lidByte/triven/commit/26b85d862aab7109bc8eaf9e3cccaa1e76109c80))
* add calendar and parse endpoints ([78445af](https://github.com/S0lidByte/triven/commit/78445af572152a0f45e68efedefd33b9b436fbf6))
* add default value for API_KEY ([bc6ff28](https://github.com/S0lidByte/triven/commit/bc6ff28ff5b1d1632f2dd2ca64743c4012ccc396))
* add ffprobe endpoint. fixed trakt id getattr on item. ([a1b23ad](https://github.com/S0lidByte/triven/commit/a1b23ad69338cf48c43f9ef4fa2a0121babd026c))
* add HTTP adapter configuration for Jackett and Prowlarr scrapers to manage connection pool size ([0c8057a](https://github.com/S0lidByte/triven/commit/0c8057aef45fcccd2c855a8413729b39020439db))
* add HTTP adapter configuration for Jackett and Prowlarr scrapers… ([#865](https://github.com/S0lidByte/triven/issues/865)) ([0c8057a](https://github.com/S0lidByte/triven/commit/0c8057aef45fcccd2c855a8413729b39020439db))
* add log back to orion ([5a81a0c](https://github.com/S0lidByte/triven/commit/5a81a0c14b76f6b90b2d4224b53948707d867040))
* add more parent item data ([25e6810](https://github.com/S0lidByte/triven/commit/25e681055c255d50421cad762d2a3c5fae9100c3))
* add proxy_url setting for trakt ([44fb11b](https://github.com/S0lidByte/triven/commit/44fb11b28a9a0782b40941f47ddaf228e2539e4e))
* add python-dotenv to load .env variables ([65a4aec](https://github.com/S0lidByte/triven/commit/65a4aec275a1f7768a77ef0227d6fb402f9a8612))
* add retry policy and connection pool configuration to request utils ([1713a51](https://github.com/S0lidByte/triven/commit/1713a5169805cabcc828b3f82204c05f796a9aa6))
* add strong typed response to scrape api endpoint ([44f047e](https://github.com/S0lidByte/triven/commit/44f047e7e00c58628fa0669f1630b80f8bbe936e))
* add summary and operation ID to abort manual scraping session endpoint ([28be3d7](https://github.com/S0lidByte/triven/commit/28be3d79f0ef3bd10b253afe94fc955900e647f5))
* add User-Agent header to torrentio request ([bb799b5](https://github.com/S0lidByte/triven/commit/bb799b57fe6ddfbc5871a87f926d211898776351))
* add x-uuid header to log upload request to get a UUID paste name that's pretty much impossible to guess ([#1303](https://github.com/S0lidByte/triven/issues/1303)) ([1ff97e3](https://github.com/S0lidByte/triven/commit/1ff97e35062a5c82f92d0e6cfde76e84839f7ddd))
* added cleaner directory log when rebuilding symlinks ([bb85517](https://github.com/S0lidByte/triven/commit/bb85517197bf10e855c1cfaa41e0d765dfd298e1))
* added default 10s max delay limit to fix hanging in RD requests ([50a1714](https://github.com/S0lidByte/triven/commit/50a1714a059afa8140a6c00b01b66a5f0c6a65c7))
* added reset streams endpoint ([0f22105](https://github.com/S0lidByte/triven/commit/0f221058d9689c8ddc44fd68a257bf66315f454e))
* address memory usage ([#787](https://github.com/S0lidByte/triven/issues/787)) ([612964e](https://github.com/S0lidByte/triven/commit/612964ee77395e99610db46febb14bd273aecc30))
* anime fix for non-anime related content ([a19e09e](https://github.com/S0lidByte/triven/commit/a19e09e91ca3a31c39563f25e9d8cbc4eca98319))
* api manual scraping fixes. wip ([7fb50f8](https://github.com/S0lidByte/triven/commit/7fb50f856d2395d2cbdc977a35e0a5ae152eecc0))
* **api:** properly return 404 instead of 500 when GET /items/{id} fails ([8fac650](https://github.com/S0lidByte/triven/commit/8fac650ee5d1070a84bed7473899604e183691ae))
* **backend:** resolve 5 post-audit regressions ([c81e642](https://github.com/S0lidByte/triven/commit/c81e642a38cdd81e9c446b74b50a4d2cbb048c11))
* **backend:** resolve 500 on /items endpoint and zilean fallback ([dcdb90b](https://github.com/S0lidByte/triven/commit/dcdb90b047fa43b8be19c9e5f915dbbbc722cc64))
* **calendar:** revert SQL JSON filter to Python — SeriesReleaseDecorator is not raw JSONB ([494d6b4](https://github.com/S0lidByte/triven/commit/494d6b4bf2b1cd8e46239784c4e7648519ed1c7e))
* **calendar:** strip timezone from iso parsed datetimes to prevent 500 comparison error ([8681692](https://github.com/S0lidByte/triven/commit/86816922c78f7d8ebb6380d0c53fd6e2620007d2))
* changed default update interval from 5m to 24h on content list services ([7074fb0](https://github.com/S0lidByte/triven/commit/7074fb0e11ec16a34980bf9242bdb4cacd050760))
* changed to speed mode by default for downloaders ([7aeca0b](https://github.com/S0lidByte/triven/commit/7aeca0bf4fe38ec6ebe7d513ca8e305ef8223b08))
* check for valid symlink video types on db reinit ([c61074f](https://github.com/S0lidByte/triven/commit/c61074f36a39418ac6f73fe2f7684d90115e31d3))
* check item instance before add from content services ([7aa48ed](https://github.com/S0lidByte/triven/commit/7aa48ede46dc553beb424d2c9d765a293e6cc7d2))
* chunk initial symlinks on re-ingest ([#882](https://github.com/S0lidByte/triven/issues/882)) ([21cd393](https://github.com/S0lidByte/triven/commit/21cd393913253678f4f580330aa4e28e114fc16f))
* **cli,vfs:** fix environment variable handling and event listener invocation ([d28ae78](https://github.com/S0lidByte/triven/commit/d28ae7850b9fdb0554c0b827eeacfd0acee1dbda))
* consolidate User-Agent header usage in Torrentio scraper ([83418d6](https://github.com/S0lidByte/triven/commit/83418d6f8095a0c74c16f20c7598d63e5841237c))
* copy attrs down to episode as well ([0372ad5](https://github.com/S0lidByte/triven/commit/0372ad5c6c35815d882a5f915d0f3fc3331aa403))
* **core:** Handle Unknown state in transition and CI PLATFORM_PAIR access ([282176e](https://github.com/S0lidByte/triven/commit/282176e9160dd922d61234dac83f7a5bec49c0c3))
* correct cache usage logic in TraktAPI ([6405dd6](https://github.com/S0lidByte/triven/commit/6405dd6b88e725af03e3a9d4a4737f03164a4017))
* correct Prowlarr capabilities ([#879](https://github.com/S0lidByte/triven/issues/879)) ([f2636e4](https://github.com/S0lidByte/triven/commit/f2636e408f66a730915cfb2f49f56e38b1faf8c9))
* correct route formatting for unblacklist_stream endpoint ([4b64e0f](https://github.com/S0lidByte/triven/commit/4b64e0f1ae405504f72bac5984bb6d280bea78a9))
* correct type hint for incomplete_retries in StatsResponse ([f91ffec](https://github.com/S0lidByte/triven/commit/f91ffece2a70af71967903847068642e58a4f51c))
* correct type hint for incomplete_retries in StatsResponse ([#839](https://github.com/S0lidByte/triven/issues/839)) ([f91ffec](https://github.com/S0lidByte/triven/commit/f91ffece2a70af71967903847068642e58a4f51c))
* corrected rate limit for Torrentio ([540ba52](https://github.com/S0lidByte/triven/commit/540ba528797637e77accb9f66f7e38c58869b9d1))
* data wipe when rate limited with subtitles enabled ([#1302](https://github.com/S0lidByte/triven/issues/1302)) ([5b51cfe](https://github.com/S0lidByte/triven/commit/5b51cfe9645f230ba86c6f4082152649868ce430))
* **debug:** import time for trace logs ([4791e6a](https://github.com/S0lidByte/triven/commit/4791e6ab29718f33a48f081e7ec36372b3b663e7))
* delete the movie relation before deleting the mediaitem ([#788](https://github.com/S0lidByte/triven/issues/788)) ([5bfe63a](https://github.com/S0lidByte/triven/commit/5bfe63aa31e78d418bb5df9a962b0ff4fe467bfe))
* detecting multiple episodes in symlink library ([#862](https://github.com/S0lidByte/triven/issues/862)) ([ebd11fd](https://github.com/S0lidByte/triven/commit/ebd11fd7d94a7763f0869bde6ed9b545d499e14e))
* disable reindexing. wip. change get items endpoint to use id instead of imdbid. ([5123567](https://github.com/S0lidByte/triven/commit/5123567d4fe9ce8ef65d4fc09fa130d19a714ef7))
* ditch RTN profiles and set 'best' profile as the new default when scraping ([4040b73](https://github.com/S0lidByte/triven/commit/4040b735b0634e51f1c8a2f5d85b2a60f0cdcb9e))
* ditch show title in season dir naming. fixes [#1234](https://github.com/S0lidByte/triven/issues/1234) ([fe436fc](https://github.com/S0lidByte/triven/commit/fe436fc071de3aab2988c6eb29f1a6f421916a63))
* **docs:** remove elfhosted from readme ([5451027](https://github.com/S0lidByte/triven/commit/54510272cc02490a4ffa17841713f6fde25846c7))
* **downloader:** fall back to Indexed when all streams exhausted ([9ab0b8a](https://github.com/S0lidByte/triven/commit/9ab0b8a107b2103722e23c8f248aeafffc956613))
* **downloader:** hotfix resolution and quality parsing bug ([dbcf7b7](https://github.com/S0lidByte/triven/commit/dbcf7b7c15856bf4450361e9b921baaec154e79f))
* duplicate item after scraping for media that isn't in the database already ([#834](https://github.com/S0lidByte/triven/issues/834)) ([4d7ac8d](https://github.com/S0lidByte/triven/commit/4d7ac8d62a22bf2453ed6e433f43f8ebdb969e5f))
* duplicate notifications being sent when using multiple service urls ([#1059](https://github.com/S0lidByte/triven/issues/1059)) ([5408d55](https://github.com/S0lidByte/triven/commit/5408d55a8c152e7ff0d61a00866b186059ab1eb4))
* enable conditional caching for Trakt API session ([#978](https://github.com/S0lidByte/triven/issues/978)) ([6b295f6](https://github.com/S0lidByte/triven/commit/6b295f6e4d2696dbaf13b121bd635c7df6287821))
* ensure item retrieval returns a valid result in get_item function ([2523993](https://github.com/S0lidByte/triven/commit/25239939a5916f6d3d3fd3018ce58be3033f9b9d))
* ensure selected files are stored in session during manual selection ([#841](https://github.com/S0lidByte/triven/issues/841)) ([86e6fd0](https://github.com/S0lidByte/triven/commit/86e6fd0f1ddd5f89800d96569288a85238ba8c80))
* Environment variable handling and improve error messages ([#1249](https://github.com/S0lidByte/triven/issues/1249)) ([4c5ac3b](https://github.com/S0lidByte/triven/commit/4c5ac3b777b29600bf5b87baad1dc0e602ee9f97))
* files sometimes not found in mount ([02b7a81](https://github.com/S0lidByte/triven/commit/02b7a81f4b6f93d06e59f06791e99e1860e3ebe9))
* fix state filter in items endpoint ([#791](https://github.com/S0lidByte/triven/issues/791)) ([1f24e4f](https://github.com/S0lidByte/triven/commit/1f24e4fe787e174a366c4e1e20f94fef263db76e))
* fixed alldebrid instantavail file processing ([#916](https://github.com/S0lidByte/triven/issues/916)) ([d2a6b5b](https://github.com/S0lidByte/triven/commit/d2a6b5bbf0e2c83e3f6f4899e8a367af72d05ae7))
* fixed api endpoints. tidied logging. fixed show/season not black… ([#1036](https://github.com/S0lidByte/triven/issues/1036)) ([0b84cca](https://github.com/S0lidByte/triven/commit/0b84ccaa7ad09a1bb178c09e8c57847b72422577))
* fixed blacklist loop on symlink failure. improved scrape on non anime show packs. ([4f29e97](https://github.com/S0lidByte/triven/commit/4f29e9797ddd45f208a902b004fd781d3eb028d8))
* fixed bug on failing to lowercase during anime check ([9c0ea94](https://github.com/S0lidByte/triven/commit/9c0ea94fe928ffc68417a93eb5439a2c70b05b0c))
* fixed comet unpack issue ([6ae2a68](https://github.com/S0lidByte/triven/commit/6ae2a686456c3c60390d635fcd6ddb24bdcd6a78))
* fixed duplicate imdb endpoint. better handling of indexing bad items during scraping ([f6595fc](https://github.com/S0lidByte/triven/commit/f6595fceb5a200beb5fe09d3a46f618e40666695))
* fixed hanging on downloader. improved logging. ([#1116](https://github.com/S0lidByte/triven/issues/1116)) ([422db78](https://github.com/S0lidByte/triven/commit/422db783e1a3f07262601478841d9576d70cb332))
* fixed incompleted items from reinit db ([add17ed](https://github.com/S0lidByte/triven/commit/add17ed5f219c2cd338501be00e7f64b71c3f7bd))
* fixed log for downloaded message ([656506f](https://github.com/S0lidByte/triven/commit/656506ffba7ed34256291a31eb882dee3b5f4de6))
* fixed notadirectoryerror on re-init symlinks ([ff97b5c](https://github.com/S0lidByte/triven/commit/ff97b5c4806be568f62a08fb014f035aa0a719bc))
* fixed rd downloading issue. added symlink repair api endpoint. ([0354889](https://github.com/S0lidByte/triven/commit/0354889b9f5db7b64ac5e252437ef0d88f669939))
* fixed RD, TB and AD support ([f945d25](https://github.com/S0lidByte/triven/commit/f945d25fe0bff83e60f6fde43c0fc27ea6314c32))
* fixed replace torrents ([8db6541](https://github.com/S0lidByte/triven/commit/8db6541f5820f52ebb8550b81010e28bf9be589a))
* fixed resume button in frontend, notifications for shows, and alldebrid missing path attr bug ([7fa60f1](https://github.com/S0lidByte/triven/commit/7fa60f1588797c5b28a3ce573cff31347e9cd362))
* fixed season and episode manual scrape session handling ([59f1e75](https://github.com/S0lidByte/triven/commit/59f1e751f87f912bfd2fc87c647bdf2f7fd54ee7))
* fixed symlink repair. added update_ongoing and retry_library as api endpoints. ([b7c3c97](https://github.com/S0lidByte/triven/commit/b7c3c970ba7ae583c1fe71d7f45fbfca81be178c))
* fixed type on env var for symlink workers ([5c50cc6](https://github.com/S0lidByte/triven/commit/5c50cc60a086f22bc0bc07dfc54ecb4447e7712d))
* fixed wrongful checking of bad dirs and images when rebuilding symlink library ([8501c36](https://github.com/S0lidByte/triven/commit/8501c3634ff03b75b7fcc4419db1e4908580b360))
* forgot to add updater files..... ([805182a](https://github.com/S0lidByte/triven/commit/805182a8648191f8b34b85697e897b6e2ef5c57b))
* frontend missing buttons. updated PTT. ([31b29f7](https://github.com/S0lidByte/triven/commit/31b29f7114f4ea6944332c2670afc8c0816d9da1))
* further improvements to validations ([f0f1a3b](https://github.com/S0lidByte/triven/commit/f0f1a3ba17129406dd0dc4ea4e008ddfc35183e9))
* future cancellation resulted in reset, retry endpoints fialing ([#817](https://github.com/S0lidByte/triven/issues/817)) ([19cedc8](https://github.com/S0lidByte/triven/commit/19cedc843382acb837c9cd23ddec522d342ed9f5))
* get your shit together goldyy ([19522df](https://github.com/S0lidByte/triven/commit/19522df4b967aae144895043024a86d4785eb2eb))
* handle create_item_from_imdb_id response exception ([d91dd25](https://github.com/S0lidByte/triven/commit/d91dd254c08fbb410706d4fc6cb97f3691ebc67c))
* handle removal of nested media items in remove_item function ([#840](https://github.com/S0lidByte/triven/issues/840)) ([2096a4e](https://github.com/S0lidByte/triven/commit/2096a4e85bd613136d9dfe353cdbd7ed0d765e3f))
* hotfix blacklist active stream ([8631008](https://github.com/S0lidByte/triven/commit/86310082d77de6550d5277ffc21c7f0a28167502))
* housekeeping ([2308ce5](https://github.com/S0lidByte/triven/commit/2308ce5d2c1462f8dec2b5a0ebbd674d466cbf08))
* im going back to bed.. ([853586f](https://github.com/S0lidByte/triven/commit/853586f9c6181cfdae763bd6b19db3444499f31c))
* improve episode validation on manual scrape ([1f866d6](https://github.com/S0lidByte/triven/commit/1f866d62b82383b240c8f7adb149c3e6ff17ae86))
* improve mediafusion validation on startup ([3511e6c](https://github.com/S0lidByte/triven/commit/3511e6cfda6fcf6045cbf9014e1e454ae4937d73))
* improve skipping special episodes/seasons ([2d3f927](https://github.com/S0lidByte/triven/commit/2d3f9274a5f4cea7bd6c8924363e6df306d8a977))
* improved episode handling on manual scraping ([#1025](https://github.com/S0lidByte/triven/issues/1025)) ([a949d94](https://github.com/S0lidByte/triven/commit/a949d94eed3af6308915c01596861da3b9782fcc))
* improved logging on retry_library and update_ongoing for clarity ([01554a5](https://github.com/S0lidByte/triven/commit/01554a5e3b93d1f8a02b7e5630e0e358ea8fb1e0))
* improved removing items from database ([e4b6e2b](https://github.com/S0lidByte/triven/commit/e4b6e2b61893517c01a35a272806a319c845dd77))
* improvements to calendar and stats endpoint ([#1262](https://github.com/S0lidByte/triven/issues/1262)) ([ac39d08](https://github.com/S0lidByte/triven/commit/ac39d08077bb60d1ec21a9f1966a77a0cea7b9ea))
* increased episode check on show/season packs from 1 to 7 ([fb24ab4](https://github.com/S0lidByte/triven/commit/fb24ab4bd58c5551cd0abf3bc8f8eefbfe2766a9))
* invalid rd instant availibility call if no infohashes should be checked ([#843](https://github.com/S0lidByte/triven/issues/843)) ([19cf38f](https://github.com/S0lidByte/triven/commit/19cf38fe0d8fefe1de341654401d0e8801b27bb1))
* **items:** enhance media item search, filtering and sorting options ([#1227](https://github.com/S0lidByte/triven/issues/1227)) ([3392e68](https://github.com/S0lidByte/triven/commit/3392e68ae6e802072d0923e39b9b90f71ab68f86))
* **items:** validate TVDB IDs before enqueuing, surface 404s to frontend ([a26547a](https://github.com/S0lidByte/triven/commit/a26547ad8931ac2247e1c2f7ca437d02a3fd7f5f))
* jackett again - my bad ([#860](https://github.com/S0lidByte/triven/issues/860)) ([703ad33](https://github.com/S0lidByte/triven/commit/703ad334c06671ecf3336beaf328e8a738bf0d87))
* jackett isinstance using list instead of tuple ([c925a5b](https://github.com/S0lidByte/triven/commit/c925a5b75a4b90af16c1ff5b04c5f2869c232b0a))
* jellyfin updating using wrong endpoint ([07e2b84](https://github.com/S0lidByte/triven/commit/07e2b8483acd48c1525030920d9f2b3c23a06766))
* listrr outputting imdbids instead of items. solves [#802](https://github.com/S0lidByte/triven/issues/802) ([502e52b](https://github.com/S0lidByte/triven/commit/502e52b5ecff8ac869de28654963fdfad3a2aa13))
* listrr response being treated as a dict ([#979](https://github.com/S0lidByte/triven/issues/979)) ([d42fb35](https://github.com/S0lidByte/triven/commit/d42fb35d873428f8e0e3bdf27e03b978f3ffc8a4))
* load dotenv before db to initialize SETTINGS_FILENAME env ([95b6140](https://github.com/S0lidByte/triven/commit/95b6140001c14173633a16475aae7da97c799697))
* lower max events added to queue ([197713a](https://github.com/S0lidByte/triven/commit/197713ae9da78eb1d674e313489f0a378c29d03a))
* lower worker count on symlink repair from 8 to 4 workers ([8380b7c](https://github.com/S0lidByte/triven/commit/8380b7cecb47484730335946f8a2e0d8758c1ab3))
* lowered symlink max workers to 4 on db init ([0481b98](https://github.com/S0lidByte/triven/commit/0481b982a2c70a1130c66c4d7e01b71dbe7649aa))
* make requests explicit. no guessing when trying to index ([0c0bf64](https://github.com/S0lidByte/triven/commit/0c0bf64d060c60c2d18e2fba1eb82d129acd0d21))
* manual scraping updated for downloader rework ([346b352](https://github.com/S0lidByte/triven/commit/346b352c3c6dfcf857b04d65a396ce06e1d70263))
* mdblist error on imdb_id as NoneType ([048cd71](https://github.com/S0lidByte/triven/commit/048cd718af36538eb2a4443ee5a9e0f57fe3d130))
* mdblist list item validation fixed ([63fc95b](https://github.com/S0lidByte/triven/commit/63fc95b7ef69cb8ffb6aeadcfa20988d834ca65a))
* mdblist nonetype on imdb_id ([10f1044](https://github.com/S0lidByte/triven/commit/10f1044792356a982c6aa3b07682c418d2fa8550))
* **mdblist:** Skips items without required IDs. ([f04f631](https://github.com/S0lidByte/triven/commit/f04f63139b35e187878e4f42c775921233f448cd))
* MediaFusion scraper. ([#850](https://github.com/S0lidByte/triven/issues/850)) ([0bbde7d](https://github.com/S0lidByte/triven/commit/0bbde7d3c0e817321b7603f4e5acc1ae80ca9f58))
* mediafusion sometimes throwing error when parsing response ([#844](https://github.com/S0lidByte/triven/issues/844)) ([9c093ac](https://github.com/S0lidByte/triven/commit/9c093ac817ba541aecc552c3e1a6170cf767d58d))
* **memory:** free httpx decoder buffers and revert thread pool to 5 ([f378bf7](https://github.com/S0lidByte/triven/commit/f378bf70fbcb85f84a05acec7eff476242eb80d3))
* minor fixes post merge ([01a506f](https://github.com/S0lidByte/triven/commit/01a506faabc675226d6a1412cb2cd3065e3437ca))
* minor prowlarr condition check fix ([fbb5b4c](https://github.com/S0lidByte/triven/commit/fbb5b4cb709de8028f91ac82c2e8ba38af0958f8))
* minor tweaks and validation handling ([#1009](https://github.com/S0lidByte/triven/issues/1009)) ([41509ba](https://github.com/S0lidByte/triven/commit/41509bacfc6b712316d57dfba6529c55707c1b7f))
* misleading message when manually adding a torrent ([#822](https://github.com/S0lidByte/triven/issues/822)) ([18cfa3b](https://github.com/S0lidByte/triven/commit/18cfa3b441dba2dc1040157b39b228db35693118))
* missing stream for completed item. ([11379dd](https://github.com/S0lidByte/triven/commit/11379dd6e863ce97139f64f422ac95f2b751f30a))
* missing update_ongoing func for api use ([05d61b5](https://github.com/S0lidByte/triven/commit/05d61b5c1e0ac344455b872c1baccb94089cf594))
* more tweaks for scrapers and fine tuning. ([b25658d](https://github.com/S0lidByte/triven/commit/b25658d21a43d2e0a097abf608c7a96216ed90ec))
* moved downloader proxy settings to parent instead of per debrid ([50d9d6e](https://github.com/S0lidByte/triven/commit/50d9d6eb5e37912beff765f7bf753cf08486216b))
* multiple logging improvements and various other fixes ([#1015](https://github.com/S0lidByte/triven/issues/1015)) ([5185dbd](https://github.com/S0lidByte/triven/commit/5185dbd8ab62953c55aba2e958d098b828d56174))
* no streams found or filtered streams from adult content throws e… ([#976](https://github.com/S0lidByte/triven/issues/976)) ([a18a66c](https://github.com/S0lidByte/triven/commit/a18a66ce8747bd1d81e119acbc320f30d03a8557))
* no streams found or filtered streams from adult content throws error ([a18a66c](https://github.com/S0lidByte/triven/commit/a18a66ce8747bd1d81e119acbc320f30d03a8557))
* notifications simplified. fixed anime type check on chinese and korean anime. ([7a98d75](https://github.com/S0lidByte/triven/commit/7a98d7512fe3416de7d8d940527a1459a1fdef4f))
* orionoid and mediafusion fixed ([52f466e](https://github.com/S0lidByte/triven/commit/52f466e35e2d2d3e2cfc9ce81f903a8c0df5e9f4))
* overseerr outputting items without imdbid's ([45528a9](https://github.com/S0lidByte/triven/commit/45528a9ee6701190dcc7c5358b2ea22365afcd60))
* plex rss startswith error ([9a2a0c1](https://github.com/S0lidByte/triven/commit/9a2a0c14211f68af523af4cdb3c8f742496a7722))
* plex watchlist not returning any items ([bf34db5](https://github.com/S0lidByte/triven/commit/bf34db52bc1fc184597e1c6721968d7a33a5b15c))
* prevent error when more than two streams with the same hash in set_torrent_rd ([c9b8010](https://github.com/S0lidByte/triven/commit/c9b80109c598a2083929214006114d3abe9d6b49))
* prevent error when more than two streams with the same hash in set_torrent_rd ([eaefd63](https://github.com/S0lidByte/triven/commit/eaefd631bf87cbdcd209204f36b716285a9c3046))
* probe media urls before adding to vfs ([#1274](https://github.com/S0lidByte/triven/issues/1274)) ([15a040e](https://github.com/S0lidByte/triven/commit/15a040e95c70e7a91b18b895c71d39a93bab78e9))
* prowlarr tz awareness ([#1308](https://github.com/S0lidByte/triven/issues/1308)) ([265bab8](https://github.com/S0lidByte/triven/commit/265bab8216918fcdca32e44133d243841e5ee843))
* prowlarr using request contextmanager when there is none ([ab2b691](https://github.com/S0lidByte/triven/commit/ab2b6911acb0f99469f0d3be3f26f3b0448a001a))
* **queue:** correct priority order to prevent starvation ([9ab0b8a](https://github.com/S0lidByte/triven/commit/9ab0b8a107b2103722e23c8f248aeafffc956613))
* raise instead of return on remove api endpoint ([1fb4574](https://github.com/S0lidByte/triven/commit/1fb45746f39c4db2b8d029f285a5b9c7798935a6))
* re-check ongoing/unreleased items ([#880](https://github.com/S0lidByte/triven/issues/880)) ([47f23fa](https://github.com/S0lidByte/triven/commit/47f23fa0d78c41473445140801f5c6a6a6e076aa))
* readtimeout issue with rd, updated timeout to 25s instead of 15s. added exception handling for this as well. ([45105db](https://github.com/S0lidByte/triven/commit/45105dbd70854d70c56f4ebec3d6ca6ea7ef1504))
* refactor and re-enable alldebrid ([4ca9ca2](https://github.com/S0lidByte/triven/commit/4ca9ca2c27203e3ed5b7b9285a77b683db542a85))
* refactor and re-enable alldebrid ([61bc680](https://github.com/S0lidByte/triven/commit/61bc6803eed86d138dd46836a1f271c1c53102c1))
* refresh dead links ([#1269](https://github.com/S0lidByte/triven/issues/1269)) ([717be70](https://github.com/S0lidByte/triven/commit/717be70698e0563b9d64fce1205013f08cc0cbad))
* refresh links on service unavailable ([#1335](https://github.com/S0lidByte/triven/issues/1335)) ([254505c](https://github.com/S0lidByte/triven/commit/254505cdee8630b1311c61cc09f90257dfd16df8))
* remove accidental cache enablement ([877ffec](https://github.com/S0lidByte/triven/commit/877ffec4c9cbcd54906f9bb86a45467c2c3974c7))
* remove add to recurring on plex watchlist ([943433c](https://github.com/S0lidByte/triven/commit/943433cba70dd9a3e51d7c51b4eb1e23d098345e))
* remove anime check from aiostreamms ([9bfdb89](https://github.com/S0lidByte/triven/commit/9bfdb8918ec803648731b56ad9a8c2cfa27843a0))
* remove catalog configuration from Mediafusion settings and scraper ([#919](https://github.com/S0lidByte/triven/issues/919)) ([fc7ed05](https://github.com/S0lidByte/triven/commit/fc7ed053dbd9c39df869c61a147bfbf8890a6503))
* remove missing attr ([5625307](https://github.com/S0lidByte/triven/commit/5625307a029bf0d59b6615958dbad2e020afb52e))
* remove movie-episode check in calendar ([edded17](https://github.com/S0lidByte/triven/commit/edded17b285f87b69109a4d8d012057c037618b8))
* remove orionoid sub check ([d2cb0d9](https://github.com/S0lidByte/triven/commit/d2cb0d9baa4be3421e5c56cafdbb6d5c024ca675))
* remove poster_path from alembic migrations temporarily ([9b327a8](https://github.com/S0lidByte/triven/commit/9b327a8b569c86201c2195d341d86af984964256))
* remove reverse on event sort ([13a278f](https://github.com/S0lidByte/triven/commit/13a278f3b76c9b28ef9fe43742c5f7d99f896fad))
* removed torbox downloader ([7513f4a](https://github.com/S0lidByte/triven/commit/7513f4a44d0d2ca81a07882b4277495c52046c00))
* removed unused functions relating to resolving duplicates ([5aec8fb](https://github.com/S0lidByte/triven/commit/5aec8fb036b9b549477304f46b6ff0548a72d7f7))
* reorder stream addition to item on manual scrape ([7c351cf](https://github.com/S0lidByte/triven/commit/7c351cfd1770767dc112000fb7f4a397ce26000c))
* reset the scraped time when replacing magnets ([82fe92d](https://github.com/S0lidByte/triven/commit/82fe92d952642408b98ea6a3f1fad51c86adffcb))
* resolve queue deadlock and stream fetch crash ([207e383](https://github.com/S0lidByte/triven/commit/207e3837f0c8e117bd198bbcbe398ab2b000044d))
* resolve trakt data fetch error ([#987](https://github.com/S0lidByte/triven/issues/987)) ([ffc630e](https://github.com/S0lidByte/triven/commit/ffc630e9a198cb1d6eff178f35624de63c2d85ea))
* respect orm when removing items ([d6722fa](https://github.com/S0lidByte/triven/commit/d6722fa41e33bcfcb9ceaac32f4be4985af40b15))
* restrict usage of comet from elfhosted instances ([77117db](https://github.com/S0lidByte/triven/commit/77117db99c2c8a78fc814aac4c42e57790744500))
* restrict usage of mediafusion from elfhosted instances ([38fc68b](https://github.com/S0lidByte/triven/commit/38fc68bc3bebd6d38cf56d713a94c7013d3d6929))
* retry api now resets scraped_at ([#816](https://github.com/S0lidByte/triven/issues/816)) ([2676fe8](https://github.com/S0lidByte/triven/commit/2676fe801fe2522b8558daaa0fbbd899c0df5dbe))
* retry scraper trigger + PlexWatchlist memory leak ([078ab18](https://github.com/S0lidByte/triven/commit/078ab1803e1e181ba8b57d360f9aa355e6732bca))
* **retry:** recursively reset scraped_at/scraped_times on child seasons and episodes ([c968ed4](https://github.com/S0lidByte/triven/commit/c968ed4b55bdccfa6583a30b0f2fe1417f2a7f6d))
* **retry:** reset failed_attempts and Failed state on child episodes ([22902b7](https://github.com/S0lidByte/triven/commit/22902b7e718baeb2299fb886b8fbfd37259088e0))
* revert max_delay in limiter back to 0 ([dc7ef05](https://github.com/S0lidByte/triven/commit/dc7ef05922ac4423ad8d0ad296af2d2366fcdcd3))
* revert schema validation, this is causing issues. ([12f4a1a](https://github.com/S0lidByte/triven/commit/12f4a1aa7d55210e1e65744c4ee8d8e082f3d68a))
* revert trakt cache checking in api ([5778217](https://github.com/S0lidByte/triven/commit/5778217f370bf1c30bb5a07b1f2bf9d48194d528))
* reverted postprocessing to patch subliminal issue ([ebc7fc9](https://github.com/S0lidByte/triven/commit/ebc7fc970cea37480db51ece2c670056c2da5239))
* rewrite prowlarr ([b13a52f](https://github.com/S0lidByte/triven/commit/b13a52ff70b034bcb36d3dacdb9c78acd63fa6e3))
* season attr bug in prowlarr ([f253cd4](https://github.com/S0lidByte/triven/commit/f253cd457f4777563437748877a0a8118859da23))
* serialization bug on media_metadata ([#1264](https://github.com/S0lidByte/triven/issues/1264)) ([086c353](https://github.com/S0lidByte/triven/commit/086c3534272c543a2e6d297cc7f2b821831ee052))
* serialize subtitles for api response ([0dd561a](https://github.com/S0lidByte/triven/commit/0dd561a11880ab4cfce4b6631b385b414b953f93))
* service endpoint response for downloaders ([#782](https://github.com/S0lidByte/triven/issues/782)) ([f2020ed](https://github.com/S0lidByte/triven/commit/f2020ed8c0007e125871329e5cd3e821a9522494))
* Show and movie states for ongoing items are now corrected ([9fe0d2b](https://github.com/S0lidByte/triven/commit/9fe0d2bb56dc498ca175bbb91c106e203ee42968))
* Show and movie states for ongoing items are now corrected ([7846539](https://github.com/S0lidByte/triven/commit/78465398f53d8f82003e2389375dd2a3eb64cef4))
* Show and movie states for ongoing items are now corrected ([a6df95c](https://github.com/S0lidByte/triven/commit/a6df95cb9f045982edcda8e56eb7edcccfc93acd))
* show completed items in calendar ([c3829ec](https://github.com/S0lidByte/triven/commit/c3829eca9ed17306daf43d5944382098a2df677f))
* simplify iteration over service sub-services ([aaad909](https://github.com/S0lidByte/triven/commit/aaad909b1c09d1aec52585323b5e5fe832d21eff))
* skip unindexable items when resetting db ([98cb2c1](https://github.com/S0lidByte/triven/commit/98cb2c12acc40fd2f2c12f79af247f89aa5638fa))
* state filter in items endpoint ([1f24e4f](https://github.com/S0lidByte/triven/commit/1f24e4fe787e174a366c4e1e20f94fef263db76e))
* stream results on stats endpoint ([ff14f85](https://github.com/S0lidByte/triven/commit/ff14f85532221997215e1a1f246a5b8041183e05))
* subtitles not initializing ([78a512a](https://github.com/S0lidByte/triven/commit/78a512a079fca05daebf5f00b0aebfc975ec2fb9))
* support files in rclone root ([6ad6d4d](https://github.com/S0lidByte/triven/commit/6ad6d4ddbf01593453c12b39773c07cd028bd261))
* swapped to use trakt indexer directly on reindex route ([315fc29](https://github.com/S0lidByte/triven/commit/315fc29461a435dd4710657ecd1231bf0da8b2bf))
* switch scrape endpoint to list input ([9ef5751](https://github.com/S0lidByte/triven/commit/9ef5751e3caa2022eeb0400de4ee80069e55abbd))
* switch to batched streaming stats endpoint for inc items ([a8a6aa9](https://github.com/S0lidByte/triven/commit/a8a6aa9f0670098441839042ab2ed3d4990860cd))
* switch to generator for reset/retry endpoints ([bf4fc0e](https://github.com/S0lidByte/triven/commit/bf4fc0e79a31f2c4d8701e09ae662ebf3c5e2b3f))
* switch to tvdb/tmdb in orionoid scraping ([50329e1](https://github.com/S0lidByte/triven/commit/50329e175bcf9bae161c1cbdf95fe5015fb1dac9))
* symlink repair error due to missing import ([c01bbff](https://github.com/S0lidByte/triven/commit/c01bbffcb9e7f1381f09070b3efab87e125b6cc7))
* temporarily use fixed plexapi dependency from fork ([#1135](https://github.com/S0lidByte/triven/issues/1135)) ([e1fcb49](https://github.com/S0lidByte/triven/commit/e1fcb495f1e38c73c043c2416f932b834e391936))
* tidy error log for torrentio outages ([91bfd58](https://github.com/S0lidByte/triven/commit/91bfd582a4ebfe318fb1e58f4ba511d6b04798a1))
* Torbox Removal ([#971](https://github.com/S0lidByte/triven/issues/971)) ([5d49499](https://github.com/S0lidByte/triven/commit/5d49499ddfc2582945048f1444a3d3445bb58cef))
* torbox scraper missing setting issue fixed. ([f4619c4](https://github.com/S0lidByte/triven/commit/f4619c437786cb1f8761b2f4b1210207e8fb72aa))
* typo in mediaitem attr ([0a67c6b](https://github.com/S0lidByte/triven/commit/0a67c6b96fc18aac7080e36265a8022a15f4bb16))
* update .env names and fix SKIP_TRAKT_CACHE ([#1001](https://github.com/S0lidByte/triven/issues/1001)) ([3504754](https://github.com/S0lidByte/triven/commit/3504754f40b9dbeb923bd160ff1148707846ebd9))
* update api with json schema ([1b7365c](https://github.com/S0lidByte/triven/commit/1b7365c77d3d121b6e7dccea2bd011fabb408aa6))
* update comet scraper ([9163c43](https://github.com/S0lidByte/triven/commit/9163c43a98c080898623d7f1b26acac890ad7046))
* update full compose with latest zilean changes ([d3ca7a4](https://github.com/S0lidByte/triven/commit/d3ca7a4abd2e0bc7cbef34ab5bbde201986acf55))
* update instance availability logic for the scrape endpoint ([#1023](https://github.com/S0lidByte/triven/issues/1023)) ([486bbff](https://github.com/S0lidByte/triven/commit/486bbfffdfbb5f3afc3196af56019c8eee681655))
* update instance availibility logic for the scrape endpoint ([486bbff](https://github.com/S0lidByte/triven/commit/486bbfffdfbb5f3afc3196af56019c8eee681655))
* update ListrrAPI validate method to use correct path ([#906](https://github.com/S0lidByte/triven/issues/906)) ([7659a37](https://github.com/S0lidByte/triven/commit/7659a37d30704b46107b6441e7a40f386ec82101))
* update notification workflow ([d768eb8](https://github.com/S0lidByte/triven/commit/d768eb8b845b771058f46216e8de267772f99394))
* update parsett from 1.6.7 to 1.6.11 (latest) ([e8e16cb](https://github.com/S0lidByte/triven/commit/e8e16cbeb415a867ef08eea047cda4d34cc885e7))
* update state filtering logic to allow 'All' as a valid state ([#870](https://github.com/S0lidByte/triven/issues/870)) ([4430d2d](https://github.com/S0lidByte/triven/commit/4430d2daf682f26b9141a3130fa869524840a2d9))
* updated calendar endpoint ([dd6ccbc](https://github.com/S0lidByte/triven/commit/dd6ccbc884dcdc78a873d68d7945328303428bb9))
* updated mediafusion and tweaked scrape func to be cleaner ([73c0bcc](https://github.com/S0lidByte/triven/commit/73c0bcc91eb99c4825764775e986057951c713ae))
* updated parsett to 1.6.2. made cached status false by default in api ([b9ae02e](https://github.com/S0lidByte/triven/commit/b9ae02e0cd9072691e1fd7eba8413fd54f359b85))
* updated sample handling for allowed video files ([8a5e849](https://github.com/S0lidByte/triven/commit/8a5e849aca371c28c418270bdbb863770389f2b7))
* updated torbox scraper to use api key. refactored scrapers slightly. added more logging to scrapers. ([afdb9f6](https://github.com/S0lidByte/triven/commit/afdb9f6f202690dae9b04e7d2c8ce5e078b94d0c))
* use temp request handler on fetching indexers ([343bc55](https://github.com/S0lidByte/triven/commit/343bc553439188aeaa2bbb3de136c5dd30487a76))
* various fixes. improved scraping and downloading. ([#1024](https://github.com/S0lidByte/triven/issues/1024)) ([ba57f75](https://github.com/S0lidByte/triven/commit/ba57f75bee691e25cd37bd78e918703fd75094ae))
* **vfs:** resolve subtitle caching, dead-link retries, and TOCTOU races ([da8a025](https://github.com/S0lidByte/triven/commit/da8a025c8bf322d625cb2fa290a6374bb0ce5d07))
* wrong attr in prowlar scraper ([b23339a](https://github.com/S0lidByte/triven/commit/b23339a3a862ed0392437ff0823b501be77bb449))
* wrong headers attr and added orionoid sub check ([91d3f7d](https://github.com/S0lidByte/triven/commit/91d3f7d87c56a2cb4cb6898b57c480d1b4df94e9))


### Performance Improvements

* **calendar:** V6 optimizations — bounded JSON query, set-based dedup, tmdb_id fallback ([ccb529f](https://github.com/S0lidByte/triven/commit/ccb529f3c88814bf5376dc0f7d790947ec9f41f5))
* **downloader:** increase thread pool to 10 and limit to 1 stream per run ([94d9357](https://github.com/S0lidByte/triven/commit/94d935799757d35e7406f9853f755de440fbf9d3))
* **requests:** Improve requests perfomance by moving to httpx library ([153c3a3](https://github.com/S0lidByte/triven/commit/153c3a3f9a1c630ab56fb581327b951231a2c87e))
* **scraping:** Improve scraping performance by removing redundant operations ([3a0a9a7](https://github.com/S0lidByte/triven/commit/3a0a9a76e448ced989331cb371486ff5cd313d44))


### Documentation

* remove duplicate service from readme ([8a9942a](https://github.com/S0lidByte/triven/commit/8a9942a20039281b00b2ddb261f75a543af13ac9))


### Miscellaneous Chores

* release 0.13.2 ([76ccbf3](https://github.com/S0lidByte/triven/commit/76ccbf3080c6cc5af267d5e8a8b59860cd26c97c))
* release 0.21.0 ([c9cc836](https://github.com/S0lidByte/triven/commit/c9cc836b5033396175e960ee8f93ab78bfc8e453))
* release 1.2.1 ([94ef103](https://github.com/S0lidByte/triven/commit/94ef1031b7d0d908f5d957d387ee29d024b5f003))


### Code Refactoring

* **db:** flip MediaItem-FilesystemEntry relationship and add automatic cleanup ([a94785b](https://github.com/S0lidByte/triven/commit/a94785be1cf5b21646caab8e8f46856bcfc648a6))

## [1.2.0](https://github.com/S0lidByte/triven/compare/v1.1.5...v1.2.0) (2026-02-28)

### Features

- **versioning:** synchronize root repository version with legacy nested state

## [1.1.5](https://github.com/S0lidByte/triven/compare/v1.1.4...v1.1.5) (2026-02-27)


### Bug Fixes

* **debug:** import time for trace logs ([4791e6a](https://github.com/S0lidByte/triven/commit/4791e6ab29718f33a48f081e7ec36372b3b663e7))
* **downloader:** fall back to Indexed when all streams exhausted ([9ab0b8a](https://github.com/S0lidByte/triven/commit/9ab0b8a107b2103722e23c8f248aeafffc956613))
* **memory:** free httpx decoder buffers and revert thread pool to 5 ([f378bf7](https://github.com/S0lidByte/triven/commit/f378bf70fbcb85f84a05acec7eff476242eb80d3))
* **queue:** correct priority order to prevent starvation ([9ab0b8a](https://github.com/S0lidByte/triven/commit/9ab0b8a107b2103722e23c8f248aeafffc956613))
* **retry:** reset failed_attempts and Failed state on child episodes ([22902b7](https://github.com/S0lidByte/triven/commit/22902b7e718baeb2299fb886b8fbfd37259088e0))


### Performance Improvements

* **downloader:** increase thread pool to 10 and limit to 1 stream per run ([94d9357](https://github.com/S0lidByte/triven/commit/94d935799757d35e7406f9853f755de440fbf9d3))

## [1.1.4](https://github.com/S0lidByte/triven/compare/v1.1.3...v1.1.4) (2026-02-27)


### Bug Fixes

* **api:** properly return 404 instead of 500 when GET /items/{id} fails ([8fac650](https://github.com/S0lidByte/triven/commit/8fac650ee5d1070a84bed7473899604e183691ae))
* **retry:** recursively reset scraped_at/scraped_times on child seasons and episodes ([c968ed4](https://github.com/S0lidByte/triven/commit/c968ed4b55bdccfa6583a30b0f2fe1417f2a7f6d))

## [1.1.3](https://github.com/S0lidByte/triven/compare/v1.1.2...v1.1.3) (2026-02-27)


### Bug Fixes

* **items:** validate TVDB IDs before enqueuing, surface 404s to frontend ([a26547a](https://github.com/S0lidByte/triven/commit/a26547ad8931ac2247e1c2f7ca437d02a3fd7f5f))

## [1.1.2](https://github.com/S0lidByte/triven/compare/v1.1.1...v1.1.2) (2026-02-27)


### Bug Fixes

* **backend:** resolve 5 post-audit regressions ([c81e642](https://github.com/S0lidByte/triven/commit/c81e642a38cdd81e9c446b74b50a4d2cbb048c11))

## [1.1.1](https://github.com/S0lidByte/triven/compare/v1.1.0...v1.1.1) (2026-02-26)


### Bug Fixes

* **backend:** resolve 500 on /items endpoint and zilean fallback ([dcdb90b](https://github.com/S0lidByte/triven/commit/dcdb90b047fa43b8be19c9e5f915dbbbc722cc64))

## [1.1.0](https://github.com/S0lidByte/triven/compare/v1.0.0...v1.1.0) (2026-02-26)


### Features

* **backend:** implement comprehensive audit fixes for performance and stability ([ded391c](https://github.com/S0lidByte/triven/commit/ded391ca90a4ad623bb9e653497f624b8b54ef42))

## [1.0.0](https://github.com/S0lidByte/triven/compare/v0.23.6...v1.0.0) (2026-02-26)


### ⚠ BREAKING CHANGES

* **db:** Database schema change requires migration or fresh database
* introduce rivenvfs, get rid of that pesky rclone mount and symlinks
* seperate from trakt to tvdb and tmdb indexers

### Features

* add aiostreams scraper and fix mediafusion scraper & update schemas ([#1340](https://github.com/S0lidByte/triven/issues/1340)) ([e221e50](https://github.com/S0lidByte/triven/commit/e221e5033e09355af6867f1f59cc0d39706d39f5))
* add custom title and IMDB ID parameters to scrape endpoints ([#1319](https://github.com/S0lidByte/triven/issues/1319)) ([ca03d85](https://github.com/S0lidByte/triven/commit/ca03d8529b4ff76619a1190ce4375a42d6d84e53))
* add debug and db related endpoints ([#1321](https://github.com/S0lidByte/triven/issues/1321)) ([3c7e26d](https://github.com/S0lidByte/triven/commit/3c7e26d899d02f737bf05b9b1c010b083db89764))
* add handling of aliases for movies/shows via Trakt ([#1248](https://github.com/S0lidByte/triven/issues/1248)) ([dc76e51](https://github.com/S0lidByte/triven/commit/dc76e51d1a5de76af73a9ac22f066f67e6727b3e))
* add HLS streaming ([895a0b5](https://github.com/S0lidByte/triven/commit/895a0b5f7515d6713f599419be6b7725581e7d5e))
* add poster path to MediaItem ([#1225](https://github.com/S0lidByte/triven/issues/1225)) ([3f6d383](https://github.com/S0lidByte/triven/commit/3f6d3830a3e4748ebca1ad6c1623e9abbb0ea78c))
* Add SSE event publishing for completed media items ([582778e](https://github.com/S0lidByte/triven/commit/582778ed507419314bafb8daa543acc48b273161))
* add state to calendar items ([5413261](https://github.com/S0lidByte/triven/commit/5413261efdc7a8c2d32c9824382345d6e83fb138))
* alldebrid provider, remove dead code etc... ([2002e85](https://github.com/S0lidByte/triven/commit/2002e85dbe2c193a64d36154d33f7578fbb690ff))
* custom naming, standardize media metadata ([#1243](https://github.com/S0lidByte/triven/issues/1243)) ([d18a318](https://github.com/S0lidByte/triven/commit/d18a318959549f3333ec6d881cf76eb797c9e20e))
* debrid-link downloader support ([b9ec1ee](https://github.com/S0lidByte/triven/commit/b9ec1eedf06285d7a46b6cc563724b2d5c98345a))
* force asyncio backend detection in HTTP clients using sniffio to prevent conflicts with other async libraries ([#1330](https://github.com/S0lidByte/triven/issues/1330)) ([2aeae95](https://github.com/S0lidByte/triven/commit/2aeae9504a06e81a6850db63c680f7770d2fd3ba))
* implement proper ratelimiting for services ([0b8b3e7](https://github.com/S0lidByte/triven/commit/0b8b3e72eaef37b00f7208c80158d5e63a9ebebd))
* include IMDb, TMDb, and TVDb IDs in state change notifications to make correlation with frontend item possible ([ba0b345](https://github.com/S0lidByte/triven/commit/ba0b3451b0b738a7dbd84859bbd7290b678c0346))
* introduce rivenvfs, get rid of that pesky rclone mount and symlinks ([722c7c4](https://github.com/S0lidByte/triven/commit/722c7c475380e57b7dc8f2bc5961cff4f61ab394))
* log all ranking denied reasons on trace for better debugging ([#1329](https://github.com/S0lidByte/triven/issues/1329)) ([f4bb33a](https://github.com/S0lidByte/triven/commit/f4bb33a43f9000e9fbaaefd18533aa4fac17cde0))
* **logging:** Adds user-configurable logging settings (enable/disable file logging, retention hours, rotation size MB, optional compression) in app settings. ([2001362](https://github.com/S0lidByte/triven/commit/20013620153276d910333e7bd736c65672ffee9e))
* manual scraping ([#1288](https://github.com/S0lidByte/triven/issues/1288)) ([1a47d92](https://github.com/S0lidByte/triven/commit/1a47d926ba599465bee9754fb16341805fd8a120))
* Media is now ffprobed after completion for more accurate metadata ([edb502e](https://github.com/S0lidByte/triven/commit/edb502ec5bf4304a908f3897d3e7b611d0a816f1))
* new file streaming endpoint ([#1304](https://github.com/S0lidByte/triven/issues/1304)) ([2542806](https://github.com/S0lidByte/triven/commit/2542806271d7c4ca3967d87c2fa034447107925a))
* schedule new releases and reindex on time ([#1209](https://github.com/S0lidByte/triven/issues/1209)) ([b4123b7](https://github.com/S0lidByte/triven/commit/b4123b702e59fe023949c689f41169f8eb16875d))
* **scrapers:** enhance and unify infohash extraction logic ([1fe201a](https://github.com/S0lidByte/triven/commit/1fe201a876a4c79034b48ece10bbc9e33ad6e2e5))
* **scrapers:** parallel infohash fetching on prowlarr/jackett ([#1241](https://github.com/S0lidByte/triven/issues/1241)) ([7b81d9a](https://github.com/S0lidByte/triven/commit/7b81d9a7117fa6955a2fdbfb565ec16ed4bd4ee5))
* seperate from trakt to tvdb and tmdb indexers ([7e7dcc5](https://github.com/S0lidByte/triven/commit/7e7dcc59aabc90567b6135ce15827b483293bcd8))
* settings api improvement ([#1333](https://github.com/S0lidByte/triven/issues/1333)) ([f777d05](https://github.com/S0lidByte/triven/commit/f777d055cf01fa756a6aedbb632893d36212dd94))
* switch to streaming over chunking ([#1217](https://github.com/S0lidByte/triven/issues/1217)) ([77c8e9d](https://github.com/S0lidByte/triven/commit/77c8e9d49ebb4b5fb2cf48cee7c852ad7dfe5b1b))


### Bug Fixes

* /remove vfs entries recursively ([391c5ef](https://github.com/S0lidByte/triven/commit/391c5ef7573f9d35bc6438ce648d2bc58d70bc11))
* add x-uuid header to log upload request to get a UUID paste name that's pretty much impossible to guess ([#1303](https://github.com/S0lidByte/triven/issues/1303)) ([1ff97e3](https://github.com/S0lidByte/triven/commit/1ff97e35062a5c82f92d0e6cfde76e84839f7ddd))
* **cli,vfs:** fix environment variable handling and event listener invocation ([d28ae78](https://github.com/S0lidByte/triven/commit/d28ae7850b9fdb0554c0b827eeacfd0acee1dbda))
* data wipe when rate limited with subtitles enabled ([#1302](https://github.com/S0lidByte/triven/issues/1302)) ([5b51cfe](https://github.com/S0lidByte/triven/commit/5b51cfe9645f230ba86c6f4082152649868ce430))
* ditch RTN profiles and set 'best' profile as the new default when scraping ([4040b73](https://github.com/S0lidByte/triven/commit/4040b735b0634e51f1c8a2f5d85b2a60f0cdcb9e))
* ditch show title in season dir naming. fixes [#1234](https://github.com/S0lidByte/triven/issues/1234) ([fe436fc](https://github.com/S0lidByte/triven/commit/fe436fc071de3aab2988c6eb29f1a6f421916a63))
* **docs:** remove elfhosted from readme ([5451027](https://github.com/S0lidByte/triven/commit/54510272cc02490a4ffa17841713f6fde25846c7))
* **downloader:** hotfix resolution and quality parsing bug ([dbcf7b7](https://github.com/S0lidByte/triven/commit/dbcf7b7c15856bf4450361e9b921baaec154e79f))
* Environment variable handling and improve error messages ([#1249](https://github.com/S0lidByte/triven/issues/1249)) ([4c5ac3b](https://github.com/S0lidByte/triven/commit/4c5ac3b777b29600bf5b87baad1dc0e602ee9f97))
* fixed incompleted items from reinit db ([add17ed](https://github.com/S0lidByte/triven/commit/add17ed5f219c2cd338501be00e7f64b71c3f7bd))
* improvements to calendar and stats endpoint ([#1262](https://github.com/S0lidByte/triven/issues/1262)) ([ac39d08](https://github.com/S0lidByte/triven/commit/ac39d08077bb60d1ec21a9f1966a77a0cea7b9ea))
* **items:** enhance media item search, filtering and sorting options ([#1227](https://github.com/S0lidByte/triven/issues/1227)) ([3392e68](https://github.com/S0lidByte/triven/commit/3392e68ae6e802072d0923e39b9b90f71ab68f86))
* load dotenv before db to initialize SETTINGS_FILENAME env ([95b6140](https://github.com/S0lidByte/triven/commit/95b6140001c14173633a16475aae7da97c799697))
* make requests explicit. no guessing when trying to index ([0c0bf64](https://github.com/S0lidByte/triven/commit/0c0bf64d060c60c2d18e2fba1eb82d129acd0d21))
* **mdblist:** Skips items without required IDs. ([f04f631](https://github.com/S0lidByte/triven/commit/f04f63139b35e187878e4f42c775921233f448cd))
* minor prowlarr condition check fix ([fbb5b4c](https://github.com/S0lidByte/triven/commit/fbb5b4cb709de8028f91ac82c2e8ba38af0958f8))
* missing update_ongoing func for api use ([05d61b5](https://github.com/S0lidByte/triven/commit/05d61b5c1e0ac344455b872c1baccb94089cf594))
* probe media urls before adding to vfs ([#1274](https://github.com/S0lidByte/triven/issues/1274)) ([15a040e](https://github.com/S0lidByte/triven/commit/15a040e95c70e7a91b18b895c71d39a93bab78e9))
* prowlarr tz awareness ([#1308](https://github.com/S0lidByte/triven/issues/1308)) ([265bab8](https://github.com/S0lidByte/triven/commit/265bab8216918fcdca32e44133d243841e5ee843))
* prowlarr using request contextmanager when there is none ([ab2b691](https://github.com/S0lidByte/triven/commit/ab2b6911acb0f99469f0d3be3f26f3b0448a001a))
* refresh dead links ([#1269](https://github.com/S0lidByte/triven/issues/1269)) ([717be70](https://github.com/S0lidByte/triven/commit/717be70698e0563b9d64fce1205013f08cc0cbad))
* refresh links on service unavailable ([#1335](https://github.com/S0lidByte/triven/issues/1335)) ([254505c](https://github.com/S0lidByte/triven/commit/254505cdee8630b1311c61cc09f90257dfd16df8))
* remove anime check from aiostreamms ([9bfdb89](https://github.com/S0lidByte/triven/commit/9bfdb8918ec803648731b56ad9a8c2cfa27843a0))
* remove movie-episode check in calendar ([edded17](https://github.com/S0lidByte/triven/commit/edded17b285f87b69109a4d8d012057c037618b8))
* remove poster_path from alembic migrations temporarily ([9b327a8](https://github.com/S0lidByte/triven/commit/9b327a8b569c86201c2195d341d86af984964256))
* removed torbox downloader ([7513f4a](https://github.com/S0lidByte/triven/commit/7513f4a44d0d2ca81a07882b4277495c52046c00))
* resolve queue deadlock and stream fetch crash ([207e383](https://github.com/S0lidByte/triven/commit/207e3837f0c8e117bd198bbcbe398ab2b000044d))
* serialization bug on media_metadata ([#1264](https://github.com/S0lidByte/triven/issues/1264)) ([086c353](https://github.com/S0lidByte/triven/commit/086c3534272c543a2e6d297cc7f2b821831ee052))
* Show and movie states for ongoing items are now corrected ([9fe0d2b](https://github.com/S0lidByte/triven/commit/9fe0d2bb56dc498ca175bbb91c106e203ee42968))
* Show and movie states for ongoing items are now corrected ([7846539](https://github.com/S0lidByte/triven/commit/78465398f53d8f82003e2389375dd2a3eb64cef4))
* Show and movie states for ongoing items are now corrected ([a6df95c](https://github.com/S0lidByte/triven/commit/a6df95cb9f045982edcda8e56eb7edcccfc93acd))
* show completed items in calendar ([c3829ec](https://github.com/S0lidByte/triven/commit/c3829eca9ed17306daf43d5944382098a2df677f))
* simplify iteration over service sub-services ([aaad909](https://github.com/S0lidByte/triven/commit/aaad909b1c09d1aec52585323b5e5fe832d21eff))
* subtitles not initializing ([78a512a](https://github.com/S0lidByte/triven/commit/78a512a079fca05daebf5f00b0aebfc975ec2fb9))
* switch to tvdb/tmdb in orionoid scraping ([50329e1](https://github.com/S0lidByte/triven/commit/50329e175bcf9bae161c1cbdf95fe5015fb1dac9))
* tidy error log for torrentio outages ([91bfd58](https://github.com/S0lidByte/triven/commit/91bfd582a4ebfe318fb1e58f4ba511d6b04798a1))
* typo in mediaitem attr ([0a67c6b](https://github.com/S0lidByte/triven/commit/0a67c6b96fc18aac7080e36265a8022a15f4bb16))
* updated calendar endpoint ([dd6ccbc](https://github.com/S0lidByte/triven/commit/dd6ccbc884dcdc78a873d68d7945328303428bb9))


### Performance Improvements

* **requests:** Improve requests perfomance by moving to httpx library ([153c3a3](https://github.com/S0lidByte/triven/commit/153c3a3f9a1c630ab56fb581327b951231a2c87e))
* **scraping:** Improve scraping performance by removing redundant operations ([3a0a9a7](https://github.com/S0lidByte/triven/commit/3a0a9a76e448ced989331cb371486ff5cd313d44))


### Code Refactoring

* **db:** flip MediaItem-FilesystemEntry relationship and add automatic cleanup ([a94785b](https://github.com/S0lidByte/triven/commit/a94785be1cf5b21646caab8e8f46856bcfc648a6))

## [0.23.6](https://github.com/rivenmedia/riven/compare/v0.23.5...v0.23.6) (2025-08-24)


### Bug Fixes

* revert max_delay in limiter back to 0 ([dc7ef05](https://github.com/rivenmedia/riven/commit/dc7ef05922ac4423ad8d0ad296af2d2366fcdcd3))

## [0.23.5](https://github.com/rivenmedia/riven/compare/v0.23.4...v0.23.5) (2025-08-20)


### Bug Fixes

* temporarily use fixed plexapi dependency from fork ([#1135](https://github.com/rivenmedia/riven/issues/1135)) ([e1fcb49](https://github.com/rivenmedia/riven/commit/e1fcb495f1e38c73c043c2416f932b834e391936))

## [0.23.4](https://github.com/rivenmedia/riven/compare/v0.23.3...v0.23.4) (2025-08-15)


### Bug Fixes

* check for valid symlink video types on db reinit ([c61074f](https://github.com/rivenmedia/riven/commit/c61074f36a39418ac6f73fe2f7684d90115e31d3))

## [0.23.3](https://github.com/rivenmedia/riven/compare/v0.23.2...v0.23.3) (2025-08-15)


### Bug Fixes

* add more parent item data ([25e6810](https://github.com/rivenmedia/riven/commit/25e681055c255d50421cad762d2a3c5fae9100c3))

## [0.23.2](https://github.com/rivenmedia/riven/compare/v0.23.1...v0.23.2) (2025-08-14)


### Bug Fixes

* add proxy_url setting for trakt ([44fb11b](https://github.com/rivenmedia/riven/commit/44fb11b28a9a0782b40941f47ddaf228e2539e4e))
* added default 10s max delay limit to fix hanging in RD requests ([50a1714](https://github.com/rivenmedia/riven/commit/50a1714a059afa8140a6c00b01b66a5f0c6a65c7))

## [0.23.1](https://github.com/rivenmedia/riven/compare/v0.23.0...v0.23.1) (2025-08-10)


### Bug Fixes

* fixed notadirectoryerror on re-init symlinks ([ff97b5c](https://github.com/rivenmedia/riven/commit/ff97b5c4806be568f62a08fb014f035aa0a719bc))

## [0.23.0](https://github.com/rivenmedia/riven/compare/v0.22.0...v0.23.0) (2025-08-06)


### Features

* **api:** added reindex api route to manually reindex items ([ed80503](https://github.com/rivenmedia/riven/commit/ed80503d106e510966040915742e16dfeb7603e7))


### Bug Fixes

* swapped to use trakt indexer directly on reindex route ([315fc29](https://github.com/rivenmedia/riven/commit/315fc29461a435dd4710657ecd1231bf0da8b2bf))

## [0.22.0](https://github.com/rivenmedia/riven/compare/v0.21.21...v0.22.0) (2025-08-05)


### Features

* Add TorBox downloader to Riven ([#1074](https://github.com/rivenmedia/riven/issues/1074)) ([9875109](https://github.com/rivenmedia/riven/commit/9875109e25c3c67cc3cdcd2cd450547dce365854))
* add TRAKT_API_CLIENT_ID env to override the default trakt client id used by trakt indexer ([7fd087f](https://github.com/rivenmedia/riven/commit/7fd087f7b46cde4b6542f1d57ca394a1b4bf28ca))
* set the media type when performing search ([#1110](https://github.com/rivenmedia/riven/issues/1110)) ([16ada64](https://github.com/rivenmedia/riven/commit/16ada643305024ac3e1b3b7f8defc1faef6aa77e))


### Bug Fixes

* fixed hanging on downloader. improved logging. ([#1116](https://github.com/rivenmedia/riven/issues/1116)) ([422db78](https://github.com/rivenmedia/riven/commit/422db783e1a3f07262601478841d9576d70cb332))
* handle create_item_from_imdb_id response exception ([d91dd25](https://github.com/rivenmedia/riven/commit/d91dd254c08fbb410706d4fc6cb97f3691ebc67c))
* readtimeout issue with rd, updated timeout to 25s instead of 15s. added exception handling for this as well. ([45105db](https://github.com/rivenmedia/riven/commit/45105dbd70854d70c56f4ebec3d6ca6ea7ef1504))

## [0.21.21](https://github.com/rivenmedia/riven/compare/v0.21.20...v0.21.21) (2025-05-12)


### Bug Fixes

* anime fix for non-anime related content ([a19e09e](https://github.com/rivenmedia/riven/commit/a19e09e91ca3a31c39563f25e9d8cbc4eca98319))
* copy attrs down to episode as well ([0372ad5](https://github.com/rivenmedia/riven/commit/0372ad5c6c35815d882a5f915d0f3fc3331aa403))
* fixed bug on failing to lowercase during anime check ([9c0ea94](https://github.com/rivenmedia/riven/commit/9c0ea94fe928ffc68417a93eb5439a2c70b05b0c))
* further improvements to validations ([f0f1a3b](https://github.com/rivenmedia/riven/commit/f0f1a3ba17129406dd0dc4ea4e008ddfc35183e9))
* im going back to bed.. ([853586f](https://github.com/rivenmedia/riven/commit/853586f9c6181cfdae763bd6b19db3444499f31c))
* restrict usage of comet from elfhosted instances ([77117db](https://github.com/rivenmedia/riven/commit/77117db99c2c8a78fc814aac4c42e57790744500))
* restrict usage of mediafusion from elfhosted instances ([38fc68b](https://github.com/rivenmedia/riven/commit/38fc68bc3bebd6d38cf56d713a94c7013d3d6929))

## [0.21.20](https://github.com/rivenmedia/riven/compare/v0.21.19...v0.21.20) (2025-04-26)


### Bug Fixes

* improve skipping special episodes/seasons ([2d3f927](https://github.com/rivenmedia/riven/commit/2d3f9274a5f4cea7bd6c8924363e6df306d8a977))
* improved logging on retry_library and update_ongoing for clarity ([01554a5](https://github.com/rivenmedia/riven/commit/01554a5e3b93d1f8a02b7e5630e0e358ea8fb1e0))
* notifications simplified. fixed anime type check on chinese and korean anime. ([7a98d75](https://github.com/rivenmedia/riven/commit/7a98d7512fe3416de7d8d940527a1459a1fdef4f))
* update parsett from 1.6.7 to 1.6.11 (latest) ([e8e16cb](https://github.com/rivenmedia/riven/commit/e8e16cbeb415a867ef08eea047cda4d34cc885e7))

## [0.21.19](https://github.com/rivenmedia/riven/compare/v0.21.18...v0.21.19) (2025-04-10)


### Bug Fixes

* duplicate notifications being sent when using multiple service urls ([#1059](https://github.com/rivenmedia/riven/issues/1059)) ([5408d55](https://github.com/rivenmedia/riven/commit/5408d55a8c152e7ff0d61a00866b186059ab1eb4))

## [0.21.18](https://github.com/rivenmedia/riven/compare/v0.21.17...v0.21.18) (2025-04-03)


### Bug Fixes

* add ffprobe endpoint. fixed trakt id getattr on item. ([a1b23ad](https://github.com/rivenmedia/riven/commit/a1b23ad69338cf48c43f9ef4fa2a0121babd026c))

## [0.21.17](https://github.com/rivenmedia/riven/compare/v0.21.16...v0.21.17) (2025-04-01)


### Bug Fixes

* switch scrape endpoint to list input ([9ef5751](https://github.com/rivenmedia/riven/commit/9ef5751e3caa2022eeb0400de4ee80069e55abbd))

## [0.21.16](https://github.com/rivenmedia/riven/compare/v0.21.15...v0.21.16) (2025-04-01)


### Bug Fixes

* add calendar and parse endpoints ([78445af](https://github.com/rivenmedia/riven/commit/78445af572152a0f45e68efedefd33b9b436fbf6))

## [0.21.15](https://github.com/rivenmedia/riven/compare/v0.21.14...v0.21.15) (2025-03-30)


### Bug Fixes

* get your shit together goldyy ([19522df](https://github.com/rivenmedia/riven/commit/19522df4b967aae144895043024a86d4785eb2eb))

## [0.21.14](https://github.com/rivenmedia/riven/compare/v0.21.13...v0.21.14) (2025-03-30)


### Bug Fixes

* add summary and operation ID to abort manual scraping session endpoint ([28be3d7](https://github.com/rivenmedia/riven/commit/28be3d79f0ef3bd10b253afe94fc955900e647f5))
* fixed resume button in frontend, notifications for shows, and alldebrid missing path attr bug ([7fa60f1](https://github.com/rivenmedia/riven/commit/7fa60f1588797c5b28a3ce573cff31347e9cd362))
* jellyfin updating using wrong endpoint ([07e2b84](https://github.com/rivenmedia/riven/commit/07e2b8483acd48c1525030920d9f2b3c23a06766))
* missing stream for completed item. ([11379dd](https://github.com/rivenmedia/riven/commit/11379dd6e863ce97139f64f422ac95f2b751f30a))
* raise instead of return on remove api endpoint ([1fb4574](https://github.com/rivenmedia/riven/commit/1fb45746f39c4db2b8d029f285a5b9c7798935a6))
* rewrite prowlarr ([b13a52f](https://github.com/rivenmedia/riven/commit/b13a52ff70b034bcb36d3dacdb9c78acd63fa6e3))
* season attr bug in prowlarr ([f253cd4](https://github.com/rivenmedia/riven/commit/f253cd457f4777563437748877a0a8118859da23))
* update comet scraper ([9163c43](https://github.com/rivenmedia/riven/commit/9163c43a98c080898623d7f1b26acac890ad7046))
* use temp request handler on fetching indexers ([343bc55](https://github.com/rivenmedia/riven/commit/343bc553439188aeaa2bbb3de136c5dd30487a76))
* wrong attr in prowlar scraper ([b23339a](https://github.com/rivenmedia/riven/commit/b23339a3a862ed0392437ff0823b501be77bb449))

## [0.21.13](https://github.com/rivenmedia/riven/compare/v0.21.12...v0.21.13) (2025-03-18)


### Bug Fixes

* updated parsett to 1.6.2. made cached status false by default in api ([b9ae02e](https://github.com/rivenmedia/riven/commit/b9ae02e0cd9072691e1fd7eba8413fd54f359b85))

## [0.21.12](https://github.com/rivenmedia/riven/compare/v0.21.11...v0.21.12) (2025-03-18)


### Bug Fixes

* add cache status on manual scrape (revert) ([26b85d8](https://github.com/rivenmedia/riven/commit/26b85d862aab7109bc8eaf9e3cccaa1e76109c80))

## [0.21.11](https://github.com/rivenmedia/riven/compare/v0.21.10...v0.21.11) (2025-03-18)


### Bug Fixes

* fixed duplicate imdb endpoint. better handling of indexing bad items during scraping ([f6595fc](https://github.com/rivenmedia/riven/commit/f6595fceb5a200beb5fe09d3a46f618e40666695))

## [0.21.10](https://github.com/rivenmedia/riven/compare/v0.21.9...v0.21.10) (2025-03-18)


### Bug Fixes

* fixed api endpoints. tidied logging. fixed show/season not black… ([#1036](https://github.com/rivenmedia/riven/issues/1036)) ([0b84cca](https://github.com/rivenmedia/riven/commit/0b84ccaa7ad09a1bb178c09e8c57847b72422577))

## [0.21.9](https://github.com/rivenmedia/riven/compare/v0.21.8...v0.21.9) (2025-03-13)


### Bug Fixes

* improve episode validation on manual scrape ([1f866d6](https://github.com/rivenmedia/riven/commit/1f866d62b82383b240c8f7adb149c3e6ff17ae86))

## [0.21.8](https://github.com/rivenmedia/riven/compare/v0.21.7...v0.21.8) (2025-03-13)


### Bug Fixes

* fixed season and episode manual scrape session handling ([59f1e75](https://github.com/rivenmedia/riven/commit/59f1e751f87f912bfd2fc87c647bdf2f7fd54ee7))

## [0.21.7](https://github.com/rivenmedia/riven/compare/v0.21.6...v0.21.7) (2025-03-13)


### Bug Fixes

* reorder stream addition to item on manual scrape ([7c351cf](https://github.com/rivenmedia/riven/commit/7c351cfd1770767dc112000fb7f4a397ce26000c))

## [0.21.6](https://github.com/rivenmedia/riven/compare/v0.21.5...v0.21.6) (2025-03-13)


### Bug Fixes

* improved episode handling on manual scraping ([#1025](https://github.com/rivenmedia/riven/issues/1025)) ([a949d94](https://github.com/rivenmedia/riven/commit/a949d94eed3af6308915c01596861da3b9782fcc))

## [0.21.5](https://github.com/rivenmedia/riven/compare/v0.21.4...v0.21.5) (2025-03-12)


### Bug Fixes

* added reset streams endpoint ([0f22105](https://github.com/rivenmedia/riven/commit/0f221058d9689c8ddc44fd68a257bf66315f454e))
* fixed blacklist loop on symlink failure. improved scrape on non anime show packs. ([4f29e97](https://github.com/rivenmedia/riven/commit/4f29e9797ddd45f208a902b004fd781d3eb028d8))
* fixed rd downloading issue. added symlink repair api endpoint. ([0354889](https://github.com/rivenmedia/riven/commit/0354889b9f5db7b64ac5e252437ef0d88f669939))
* fixed symlink repair. added update_ongoing and retry_library as api endpoints. ([b7c3c97](https://github.com/rivenmedia/riven/commit/b7c3c970ba7ae583c1fe71d7f45fbfca81be178c))
* increased episode check on show/season packs from 1 to 7 ([fb24ab4](https://github.com/rivenmedia/riven/commit/fb24ab4bd58c5551cd0abf3bc8f8eefbfe2766a9))
* revert trakt cache checking in api ([5778217](https://github.com/rivenmedia/riven/commit/5778217f370bf1c30bb5a07b1f2bf9d48194d528))
* symlink repair error due to missing import ([c01bbff](https://github.com/rivenmedia/riven/commit/c01bbffcb9e7f1381f09070b3efab87e125b6cc7))
* update instance availability logic for the scrape endpoint ([#1023](https://github.com/rivenmedia/riven/issues/1023)) ([486bbff](https://github.com/rivenmedia/riven/commit/486bbfffdfbb5f3afc3196af56019c8eee681655))
* update instance availibility logic for the scrape endpoint ([486bbff](https://github.com/rivenmedia/riven/commit/486bbfffdfbb5f3afc3196af56019c8eee681655))
* various fixes. improved scraping and downloading. ([#1024](https://github.com/rivenmedia/riven/issues/1024)) ([ba57f75](https://github.com/rivenmedia/riven/commit/ba57f75bee691e25cd37bd78e918703fd75094ae))

## [0.21.4](https://github.com/rivenmedia/riven/compare/v0.21.3...v0.21.4) (2025-02-28)


### Bug Fixes

* frontend missing buttons. updated PTT. ([31b29f7](https://github.com/rivenmedia/riven/commit/31b29f7114f4ea6944332c2670afc8c0816d9da1))

## [0.21.3](https://github.com/rivenmedia/riven/compare/v0.21.2...v0.21.3) (2025-02-28)


### Bug Fixes

* multiple logging improvements and various other fixes ([#1015](https://github.com/rivenmedia/riven/issues/1015)) ([5185dbd](https://github.com/rivenmedia/riven/commit/5185dbd8ab62953c55aba2e958d098b828d56174))

## [0.21.2](https://github.com/rivenmedia/riven/compare/v0.21.1...v0.21.2) (2025-02-26)


### Bug Fixes

* reverted postprocessing to patch subliminal issue ([ebc7fc9](https://github.com/rivenmedia/riven/commit/ebc7fc970cea37480db51ece2c670056c2da5239))

## [0.21.1](https://github.com/rivenmedia/riven/compare/v0.21.0...v0.21.1) (2025-02-25)


### Bug Fixes

* correct cache usage logic in TraktAPI ([6405dd6](https://github.com/rivenmedia/riven/commit/6405dd6b88e725af03e3a9d4a4737f03164a4017))
* ensure item retrieval returns a valid result in get_item function ([2523993](https://github.com/rivenmedia/riven/commit/25239939a5916f6d3d3fd3018ce58be3033f9b9d))
* minor tweaks and validation handling ([#1009](https://github.com/rivenmedia/riven/issues/1009)) ([41509ba](https://github.com/rivenmedia/riven/commit/41509bacfc6b712316d57dfba6529c55707c1b7f))

## [0.21.0](https://github.com/rivenmedia/riven/compare/v0.20.1...v0.21.0) (2025-02-20)


### ⚠ BREAKING CHANGES

* Torbox Removal ([#971](https://github.com/rivenmedia/riven/issues/971))

### Features

* Add 6th retry attempt to symlinker ([#926](https://github.com/rivenmedia/riven/issues/926)) ([6d43d7f](https://github.com/rivenmedia/riven/commit/6d43d7f34bacb82ad8e2cca08f6ab15c6b3a2e2c))
* add extended websocket support ([#1007](https://github.com/rivenmedia/riven/issues/1007)) ([16ac0e4](https://github.com/rivenmedia/riven/commit/16ac0e482b3f64edca4f02e9bd224c90c9c255ec))
* add pause and failed states. fixed mediafusion. added more logging to parsing. ([#977](https://github.com/rivenmedia/riven/issues/977)) ([2dc1498](https://github.com/rivenmedia/riven/commit/2dc14984dc467d5c800fc7060cf97163441e5d90))
* add proxy_url to torrentio ([#994](https://github.com/rivenmedia/riven/issues/994)) ([d1ad6fd](https://github.com/rivenmedia/riven/commit/d1ad6fdab429ac24ddf8d309e33a5696e88bd9ac))
* add RIVEN_SETTINGS_FILENAME env ([#993](https://github.com/rivenmedia/riven/issues/993)) ([2eb98ca](https://github.com/rivenmedia/riven/commit/2eb98cad97190650fddd8cfb54ff4353641312f2))


### Bug Fixes

* add alldebrid as option in mediafusion ([42829a2](https://github.com/rivenmedia/riven/commit/42829a2e245169443187ca581bf2dce190f1c7c9))
* add strong typed response to scrape api endpoint ([44f047e](https://github.com/rivenmedia/riven/commit/44f047e7e00c58628fa0669f1630b80f8bbe936e))
* api manual scraping fixes. wip ([7fb50f8](https://github.com/rivenmedia/riven/commit/7fb50f856d2395d2cbdc977a35e0a5ae152eecc0))
* correct route formatting for unblacklist_stream endpoint ([4b64e0f](https://github.com/rivenmedia/riven/commit/4b64e0f1ae405504f72bac5984bb6d280bea78a9))
* enable conditional caching for Trakt API session ([#978](https://github.com/rivenmedia/riven/issues/978)) ([6b295f6](https://github.com/rivenmedia/riven/commit/6b295f6e4d2696dbaf13b121bd635c7df6287821))
* fixed alldebrid instantavail file processing ([#916](https://github.com/rivenmedia/riven/issues/916)) ([d2a6b5b](https://github.com/rivenmedia/riven/commit/d2a6b5bbf0e2c83e3f6f4899e8a367af72d05ae7))
* listrr response being treated as a dict ([#979](https://github.com/rivenmedia/riven/issues/979)) ([d42fb35](https://github.com/rivenmedia/riven/commit/d42fb35d873428f8e0e3bdf27e03b978f3ffc8a4))
* manual scraping updated for downloader rework ([346b352](https://github.com/rivenmedia/riven/commit/346b352c3c6dfcf857b04d65a396ce06e1d70263))
* no streams found or filtered streams from adult content throws e… ([#976](https://github.com/rivenmedia/riven/issues/976)) ([a18a66c](https://github.com/rivenmedia/riven/commit/a18a66ce8747bd1d81e119acbc320f30d03a8557))
* no streams found or filtered streams from adult content throws error ([a18a66c](https://github.com/rivenmedia/riven/commit/a18a66ce8747bd1d81e119acbc320f30d03a8557))
* remove catalog configuration from Mediafusion settings and scraper ([#919](https://github.com/rivenmedia/riven/issues/919)) ([fc7ed05](https://github.com/rivenmedia/riven/commit/fc7ed053dbd9c39df869c61a147bfbf8890a6503))
* resolve trakt data fetch error ([#987](https://github.com/rivenmedia/riven/issues/987)) ([ffc630e](https://github.com/rivenmedia/riven/commit/ffc630e9a198cb1d6eff178f35624de63c2d85ea))
* Torbox Removal ([#971](https://github.com/rivenmedia/riven/issues/971)) ([5d49499](https://github.com/rivenmedia/riven/commit/5d49499ddfc2582945048f1444a3d3445bb58cef))
* update .env names and fix SKIP_TRAKT_CACHE ([#1001](https://github.com/rivenmedia/riven/issues/1001)) ([3504754](https://github.com/rivenmedia/riven/commit/3504754f40b9dbeb923bd160ff1148707846ebd9))
* update ListrrAPI validate method to use correct path ([#906](https://github.com/rivenmedia/riven/issues/906)) ([7659a37](https://github.com/rivenmedia/riven/commit/7659a37d30704b46107b6441e7a40f386ec82101))
* updated sample handling for allowed video files ([8a5e849](https://github.com/rivenmedia/riven/commit/8a5e849aca371c28c418270bdbb863770389f2b7))


### Miscellaneous Chores

* release 0.21.0 ([c9cc836](https://github.com/rivenmedia/riven/commit/c9cc836b5033396175e960ee8f93ab78bfc8e453))

## [0.20.1](https://github.com/rivenmedia/riven/compare/v0.20.0...v0.20.1) (2024-11-27)


### Bug Fixes

* add User-Agent header to torrentio request ([bb799b5](https://github.com/rivenmedia/riven/commit/bb799b57fe6ddfbc5871a87f926d211898776351))
* consolidate User-Agent header usage in Torrentio scraper ([83418d6](https://github.com/rivenmedia/riven/commit/83418d6f8095a0c74c16f20c7598d63e5841237c))
* fixed RD, TB and AD support ([f945d25](https://github.com/rivenmedia/riven/commit/f945d25fe0bff83e60f6fde43c0fc27ea6314c32))
* improve mediafusion validation on startup ([3511e6c](https://github.com/rivenmedia/riven/commit/3511e6cfda6fcf6045cbf9014e1e454ae4937d73))
* moved downloader proxy settings to parent instead of per debrid ([50d9d6e](https://github.com/rivenmedia/riven/commit/50d9d6eb5e37912beff765f7bf753cf08486216b))

## [0.20.0](https://github.com/rivenmedia/riven/compare/v0.19.0...v0.20.0) (2024-11-20)


### Features

* add denied reasoning when trashing torrents and added adult parsing ([#888](https://github.com/rivenmedia/riven/issues/888)) ([d3b5293](https://github.com/rivenmedia/riven/commit/d3b5293dfdb07c7466ff77f7dba16754fbfa7d79))

## [0.19.0](https://github.com/rivenmedia/riven/compare/v0.18.0...v0.19.0) (2024-11-14)


### Features

* add reindexing of movie/shows in unreleased or ongoing state ([139d936](https://github.com/rivenmedia/riven/commit/139d936442de4d5a37e32fb482beb2e65557464c))
* added upload logs endpoint to be used by frontend ([3ad6cae](https://github.com/rivenmedia/riven/commit/3ad6caeb6b0299cf60314ca2f87a76e30eba57be))
* implement filesize validation for movies and episodes ([#869](https://github.com/rivenmedia/riven/issues/869)) ([d1041db](https://github.com/rivenmedia/riven/commit/d1041db78c295873f8f5cf572d9f296704c85506))


### Bug Fixes

* added cleaner directory log when rebuilding symlinks ([bb85517](https://github.com/rivenmedia/riven/commit/bb85517197bf10e855c1cfaa41e0d765dfd298e1))
* chunk initial symlinks on re-ingest ([#882](https://github.com/rivenmedia/riven/issues/882)) ([21cd393](https://github.com/rivenmedia/riven/commit/21cd393913253678f4f580330aa4e28e114fc16f))
* correct Prowlarr capabilities ([#879](https://github.com/rivenmedia/riven/issues/879)) ([f2636e4](https://github.com/rivenmedia/riven/commit/f2636e408f66a730915cfb2f49f56e38b1faf8c9))
* detecting multiple episodes in symlink library ([#862](https://github.com/rivenmedia/riven/issues/862)) ([ebd11fd](https://github.com/rivenmedia/riven/commit/ebd11fd7d94a7763f0869bde6ed9b545d499e14e))
* disable reindexing. wip. change get items endpoint to use id instead of imdbid. ([5123567](https://github.com/rivenmedia/riven/commit/5123567d4fe9ce8ef65d4fc09fa130d19a714ef7))
* more tweaks for scrapers and fine tuning. ([b25658d](https://github.com/rivenmedia/riven/commit/b25658d21a43d2e0a097abf608c7a96216ed90ec))
* re-check ongoing/unreleased items ([#880](https://github.com/rivenmedia/riven/issues/880)) ([47f23fa](https://github.com/rivenmedia/riven/commit/47f23fa0d78c41473445140801f5c6a6a6e076aa))
* skip unindexable items when resetting db ([98cb2c1](https://github.com/rivenmedia/riven/commit/98cb2c12acc40fd2f2c12f79af247f89aa5638fa))
* update state filtering logic to allow 'All' as a valid state ([#870](https://github.com/rivenmedia/riven/issues/870)) ([4430d2d](https://github.com/rivenmedia/riven/commit/4430d2daf682f26b9141a3130fa869524840a2d9))
* updated mediafusion and tweaked scrape func to be cleaner ([73c0bcc](https://github.com/rivenmedia/riven/commit/73c0bcc91eb99c4825764775e986057951c713ae))
* updated torbox scraper to use api key. refactored scrapers slightly. added more logging to scrapers. ([afdb9f6](https://github.com/rivenmedia/riven/commit/afdb9f6f202690dae9b04e7d2c8ce5e078b94d0c))

## [0.18.0](https://github.com/rivenmedia/riven/compare/v0.17.0...v0.18.0) (2024-11-06)


### Features

* add retry policy and connection pool configuration to request utils ([#864](https://github.com/rivenmedia/riven/issues/864)) ([1713a51](https://github.com/rivenmedia/riven/commit/1713a5169805cabcc828b3f82204c05f796a9aa6))


### Bug Fixes

* add HTTP adapter configuration for Jackett and Prowlarr scrapers to manage connection pool size ([0c8057a](https://github.com/rivenmedia/riven/commit/0c8057aef45fcccd2c855a8413729b39020439db))
* add HTTP adapter configuration for Jackett and Prowlarr scrapers… ([#865](https://github.com/rivenmedia/riven/issues/865)) ([0c8057a](https://github.com/rivenmedia/riven/commit/0c8057aef45fcccd2c855a8413729b39020439db))
* fixed log for downloaded message ([656506f](https://github.com/rivenmedia/riven/commit/656506ffba7ed34256291a31eb882dee3b5f4de6))
* remove orionoid sub check ([d2cb0d9](https://github.com/rivenmedia/riven/commit/d2cb0d9baa4be3421e5c56cafdbb6d5c024ca675))
* removed unused functions relating to resolving duplicates ([5aec8fb](https://github.com/rivenmedia/riven/commit/5aec8fb036b9b549477304f46b6ff0548a72d7f7))
* wrong headers attr and added orionoid sub check ([91d3f7d](https://github.com/rivenmedia/riven/commit/91d3f7d87c56a2cb4cb6898b57c480d1b4df94e9))

## [0.17.0](https://github.com/rivenmedia/riven/compare/v0.16.2...v0.17.0) (2024-11-05)


### Features

* add manual torrent adding ([#785](https://github.com/rivenmedia/riven/issues/785)) ([acb22ce](https://github.com/rivenmedia/riven/commit/acb22ce9bb54a09a542e1a587181eb731700243e))
* Add Most Wanted items from Trakt ([#777](https://github.com/rivenmedia/riven/issues/777)) ([325df42](https://github.com/rivenmedia/riven/commit/325df42989e8d6d841ab625284c54d78b9dc02d1))
* add rate limiting tests and update dependencies ([#857](https://github.com/rivenmedia/riven/issues/857)) ([27c8534](https://github.com/rivenmedia/riven/commit/27c8534f3084404f80e6bf8fc01b1be0b9d98ad8))
* auth bearer authentication ([0de32fd](https://github.com/rivenmedia/riven/commit/0de32fd9e7255c8c91aae4cecb428cabe180aea9))
* database migrations, so long db resets ([#858](https://github.com/rivenmedia/riven/issues/858)) ([14e818f](https://github.com/rivenmedia/riven/commit/14e818f1b84870ce7cd0af62319685a62cc32c1a))
* enhance session management and event processing ([#842](https://github.com/rivenmedia/riven/issues/842)) ([13aa94e](https://github.com/rivenmedia/riven/commit/13aa94e5587661770d385d634fa1a3cef9b0d882))
* filesize filter ([d2f8374](https://github.com/rivenmedia/riven/commit/d2f8374ae95fc763842750a67d1d9b9f3c545a8d))
* integrate dependency injection with kink library ([#859](https://github.com/rivenmedia/riven/issues/859)) ([ed5fb2c](https://github.com/rivenmedia/riven/commit/ed5fb2cb1a33ad00fa332c11bbbcd67017fe9695))
* requests second pass ([#848](https://github.com/rivenmedia/riven/issues/848)) ([d41c2ff](https://github.com/rivenmedia/riven/commit/d41c2ff33cc1e88325da6c8f9e10c24199eeb291))
* stream management endpoints ([d75149e](https://github.com/rivenmedia/riven/commit/d75149eb5b246bf7312ddb3d3fac85417e2cb215))
* we now server sse via /stream ([efbc471](https://github.com/rivenmedia/riven/commit/efbc471e4f4429c098df2a601b3f3c42b98afbb7))


### Bug Fixes

* add default value for API_KEY ([bc6ff28](https://github.com/rivenmedia/riven/commit/bc6ff28ff5b1d1632f2dd2ca64743c4012ccc396))
* add python-dotenv to load .env variables ([65a4aec](https://github.com/rivenmedia/riven/commit/65a4aec275a1f7768a77ef0227d6fb402f9a8612))
* correct type hint for incomplete_retries in StatsResponse ([#839](https://github.com/rivenmedia/riven/issues/839)) ([f91ffec](https://github.com/rivenmedia/riven/commit/f91ffece2a70af71967903847068642e58a4f51c))
* duplicate item after scraping for media that isn't in the database already ([#834](https://github.com/rivenmedia/riven/issues/834)) ([4d7ac8d](https://github.com/rivenmedia/riven/commit/4d7ac8d62a22bf2453ed6e433f43f8ebdb969e5f))
* ensure selected files are stored in session during manual selection ([#841](https://github.com/rivenmedia/riven/issues/841)) ([86e6fd0](https://github.com/rivenmedia/riven/commit/86e6fd0f1ddd5f89800d96569288a85238ba8c80))
* files sometimes not found in mount ([02b7a81](https://github.com/rivenmedia/riven/commit/02b7a81f4b6f93d06e59f06791e99e1860e3ebe9))
* future cancellation resulted in reset, retry endpoints fialing ([#817](https://github.com/rivenmedia/riven/issues/817)) ([19cedc8](https://github.com/rivenmedia/riven/commit/19cedc843382acb837c9cd23ddec522d342ed9f5))
* handle removal of nested media items in remove_item function ([#840](https://github.com/rivenmedia/riven/issues/840)) ([2096a4e](https://github.com/rivenmedia/riven/commit/2096a4e85bd613136d9dfe353cdbd7ed0d765e3f))
* hotfix blacklist active stream ([8631008](https://github.com/rivenmedia/riven/commit/86310082d77de6550d5277ffc21c7f0a28167502))
* invalid rd instant availibility call if no infohashes should be checked ([#843](https://github.com/rivenmedia/riven/issues/843)) ([19cf38f](https://github.com/rivenmedia/riven/commit/19cf38fe0d8fefe1de341654401d0e8801b27bb1))
* jackett again - my bad ([#860](https://github.com/rivenmedia/riven/issues/860)) ([703ad33](https://github.com/rivenmedia/riven/commit/703ad334c06671ecf3336beaf328e8a738bf0d87))
* MediaFusion scraper. ([#850](https://github.com/rivenmedia/riven/issues/850)) ([0bbde7d](https://github.com/rivenmedia/riven/commit/0bbde7d3c0e817321b7603f4e5acc1ae80ca9f58))
* mediafusion sometimes throwing error when parsing response ([#844](https://github.com/rivenmedia/riven/issues/844)) ([9c093ac](https://github.com/rivenmedia/riven/commit/9c093ac817ba541aecc552c3e1a6170cf767d58d))
* misleading message when manually adding a torrent ([#822](https://github.com/rivenmedia/riven/issues/822)) ([18cfa3b](https://github.com/rivenmedia/riven/commit/18cfa3b441dba2dc1040157b39b228db35693118))
* overseerr outputting items without imdbid's ([45528a9](https://github.com/rivenmedia/riven/commit/45528a9ee6701190dcc7c5358b2ea22365afcd60))
* remove accidental cache enablement ([877ffec](https://github.com/rivenmedia/riven/commit/877ffec4c9cbcd54906f9bb86a45467c2c3974c7))
* retry api now resets scraped_at ([#816](https://github.com/rivenmedia/riven/issues/816)) ([2676fe8](https://github.com/rivenmedia/riven/commit/2676fe801fe2522b8558daaa0fbbd899c0df5dbe))

## [0.16.2](https://github.com/rivenmedia/riven/compare/v0.16.1...v0.16.2) (2024-10-20)


### Bug Fixes

* fixed replace torrents ([8db6541](https://github.com/rivenmedia/riven/commit/8db6541f5820f52ebb8550b81010e28bf9be589a))

## [0.16.1](https://github.com/rivenmedia/riven/compare/v0.16.0...v0.16.1) (2024-10-19)


### Bug Fixes

* check item instance before add from content services ([7aa48ed](https://github.com/rivenmedia/riven/commit/7aa48ede46dc553beb424d2c9d765a293e6cc7d2))
* listrr outputting imdbids instead of items. solves [#802](https://github.com/rivenmedia/riven/issues/802) ([502e52b](https://github.com/rivenmedia/riven/commit/502e52b5ecff8ac869de28654963fdfad3a2aa13))

## [0.16.0](https://github.com/rivenmedia/riven/compare/v0.15.3...v0.16.0) (2024-10-18)


### Features

* Add debugpy as optional to entrypoint script if DEBUG env variable is set to anything. ([24904fc](https://github.com/rivenmedia/riven/commit/24904fcc27ccba96dfa13245f8eb3add096b36dd))
* Types for the FastAPI API and API refactor ([#748](https://github.com/rivenmedia/riven/issues/748)) ([9eec02d](https://github.com/rivenmedia/riven/commit/9eec02dd65ace8598edc8822f1c1d69c5a5b1537))


### Bug Fixes

* address memory usage ([#787](https://github.com/rivenmedia/riven/issues/787)) ([612964e](https://github.com/rivenmedia/riven/commit/612964ee77395e99610db46febb14bd273aecc30))
* changed default update interval from 5m to 24h on content list services ([7074fb0](https://github.com/rivenmedia/riven/commit/7074fb0e11ec16a34980bf9242bdb4cacd050760))
* delete the movie relation before deleting the mediaitem ([#788](https://github.com/rivenmedia/riven/issues/788)) ([5bfe63a](https://github.com/rivenmedia/riven/commit/5bfe63aa31e78d418bb5df9a962b0ff4fe467bfe))
* fix state filter in items endpoint ([#791](https://github.com/rivenmedia/riven/issues/791)) ([1f24e4f](https://github.com/rivenmedia/riven/commit/1f24e4fe787e174a366c4e1e20f94fef263db76e))
* fixed wrongful checking of bad dirs and images when rebuilding symlink library ([8501c36](https://github.com/rivenmedia/riven/commit/8501c3634ff03b75b7fcc4419db1e4908580b360))
* improved removing items from database ([e4b6e2b](https://github.com/rivenmedia/riven/commit/e4b6e2b61893517c01a35a272806a319c845dd77))
* lower max events added to queue ([197713a](https://github.com/rivenmedia/riven/commit/197713ae9da78eb1d674e313489f0a378c29d03a))
* minor fixes post merge ([01a506f](https://github.com/rivenmedia/riven/commit/01a506faabc675226d6a1412cb2cd3065e3437ca))
* plex watchlist not returning any items ([bf34db5](https://github.com/rivenmedia/riven/commit/bf34db52bc1fc184597e1c6721968d7a33a5b15c))
* remove add to recurring on plex watchlist ([943433c](https://github.com/rivenmedia/riven/commit/943433cba70dd9a3e51d7c51b4eb1e23d098345e))
* reset the scraped time when replacing magnets ([82fe92d](https://github.com/rivenmedia/riven/commit/82fe92d952642408b98ea6a3f1fad51c86adffcb))
* respect orm when removing items ([d6722fa](https://github.com/rivenmedia/riven/commit/d6722fa41e33bcfcb9ceaac32f4be4985af40b15))
* serialize subtitles for api response ([0dd561a](https://github.com/rivenmedia/riven/commit/0dd561a11880ab4cfce4b6631b385b414b953f93))
* service endpoint response for downloaders ([#782](https://github.com/rivenmedia/riven/issues/782)) ([f2020ed](https://github.com/rivenmedia/riven/commit/f2020ed8c0007e125871329e5cd3e821a9522494))
* state filter in items endpoint ([1f24e4f](https://github.com/rivenmedia/riven/commit/1f24e4fe787e174a366c4e1e20f94fef263db76e))
* stream results on stats endpoint ([ff14f85](https://github.com/rivenmedia/riven/commit/ff14f85532221997215e1a1f246a5b8041183e05))
* switch to batched streaming stats endpoint for inc items ([a8a6aa9](https://github.com/rivenmedia/riven/commit/a8a6aa9f0670098441839042ab2ed3d4990860cd))
* switch to generator for reset/retry endpoints ([bf4fc0e](https://github.com/rivenmedia/riven/commit/bf4fc0e79a31f2c4d8701e09ae662ebf3c5e2b3f))
* update full compose with latest zilean changes ([d3ca7a4](https://github.com/rivenmedia/riven/commit/d3ca7a4abd2e0bc7cbef34ab5bbde201986acf55))


### Documentation

* remove duplicate service from readme ([8a9942a](https://github.com/rivenmedia/riven/commit/8a9942a20039281b00b2ddb261f75a543af13ac9))

## [0.15.3](https://github.com/rivenmedia/riven/compare/v0.15.2...v0.15.3) (2024-10-03)


### Bug Fixes

* fixed comet unpack issue ([6ae2a68](https://github.com/rivenmedia/riven/commit/6ae2a686456c3c60390d635fcd6ddb24bdcd6a78))

## [0.15.2](https://github.com/rivenmedia/riven/compare/v0.15.1...v0.15.2) (2024-10-01)


### Bug Fixes

* add log back to orion ([5a81a0c](https://github.com/rivenmedia/riven/commit/5a81a0c14b76f6b90b2d4224b53948707d867040))
* changed to speed mode by default for downloaders ([7aeca0b](https://github.com/rivenmedia/riven/commit/7aeca0bf4fe38ec6ebe7d513ca8e305ef8223b08))
* orionoid and mediafusion fixed ([52f466e](https://github.com/rivenmedia/riven/commit/52f466e35e2d2d3e2cfc9ce81f903a8c0df5e9f4))
* prevent error when more than two streams with the same hash in set_torrent_rd ([c9b8010](https://github.com/rivenmedia/riven/commit/c9b80109c598a2083929214006114d3abe9d6b49))
* refactor and re-enable alldebrid ([4ca9ca2](https://github.com/rivenmedia/riven/commit/4ca9ca2c27203e3ed5b7b9285a77b683db542a85))
* refactor and re-enable alldebrid ([61bc680](https://github.com/rivenmedia/riven/commit/61bc6803eed86d138dd46836a1f271c1c53102c1))
* support files in rclone root ([6ad6d4d](https://github.com/rivenmedia/riven/commit/6ad6d4ddbf01593453c12b39773c07cd028bd261))

## [0.15.1](https://github.com/rivenmedia/riven/compare/v0.15.0...v0.15.1) (2024-09-29)


### Bug Fixes

* prevent error when more than two streams with the same hash in set_torrent_rd ([eaefd63](https://github.com/rivenmedia/riven/commit/eaefd631bf87cbdcd209204f36b716285a9c3046))

## [0.15.0](https://github.com/rivenmedia/riven/compare/v0.14.2...v0.15.0) (2024-09-26)


### Features

* add magnets for use in frontend ([7fc5b1b](https://github.com/rivenmedia/riven/commit/7fc5b1b9be4b662a7ac3c2056cedab80e675a447))
* added magnet handling for use in frontend ([40636dc](https://github.com/rivenmedia/riven/commit/40636dc35e5545ee5c3669145f40f1915c36b212))


### Bug Fixes

* housekeeping ([2308ce5](https://github.com/rivenmedia/riven/commit/2308ce5d2c1462f8dec2b5a0ebbd674d466cbf08))

## [0.14.2](https://github.com/rivenmedia/riven/compare/v0.14.1...v0.14.2) (2024-09-26)


### Bug Fixes

* lower worker count on symlink repair from 8 to 4 workers ([8380b7c](https://github.com/rivenmedia/riven/commit/8380b7cecb47484730335946f8a2e0d8758c1ab3))
* remove reverse on event sort ([13a278f](https://github.com/rivenmedia/riven/commit/13a278f3b76c9b28ef9fe43742c5f7d99f896fad))

## [0.14.1](https://github.com/rivenmedia/riven/compare/v0.14.0...v0.14.1) (2024-09-24)


### Bug Fixes

* update notification workflow ([d768eb8](https://github.com/rivenmedia/riven/commit/d768eb8b845b771058f46216e8de267772f99394))

## [0.14.0](https://github.com/rivenmedia/riven/compare/v0.13.3...v0.14.0) (2024-09-24)


### Features

* add manual scrape endpoint. fixed mdblist empty list issue. other small tweaks. ([57f23d6](https://github.com/rivenmedia/riven/commit/57f23d63ffeb575b32d6fe050fa72ea1ca21cc85))


### Bug Fixes

* torbox scraper missing setting issue fixed. ([f4619c4](https://github.com/rivenmedia/riven/commit/f4619c437786cb1f8761b2f4b1210207e8fb72aa))

## [0.13.3](https://github.com/rivenmedia/riven/compare/v0.13.2...v0.13.3) (2024-09-22)


### Bug Fixes

* mdblist error on imdb_id as NoneType ([048cd71](https://github.com/rivenmedia/riven/commit/048cd718af36538eb2a4443ee5a9e0f57fe3d130))

## [0.13.2](https://github.com/rivenmedia/riven/compare/v0.13.1...v0.13.2) (2024-09-22)


### Features

* add jellyfin & emby support. ([b600b6c](https://github.com/rivenmedia/riven/commit/b600b6ccb0cd50ad15e7a36465151793c766270e))


### Bug Fixes

* forgot to add updater files..... ([805182a](https://github.com/rivenmedia/riven/commit/805182a8648191f8b34b85697e897b6e2ef5c57b))


### Miscellaneous Chores

* release 0.13.2 ([76ccbf3](https://github.com/rivenmedia/riven/commit/76ccbf3080c6cc5af267d5e8a8b59860cd26c97c))

## [0.13.1](https://github.com/rivenmedia/riven/compare/v0.13.0...v0.13.1) (2024-09-22)


### Bug Fixes

* jackett isinstance using list instead of tuple ([c925a5b](https://github.com/rivenmedia/riven/commit/c925a5b75a4b90af16c1ff5b04c5f2869c232b0a))

## [0.13.0](https://github.com/rivenmedia/riven/compare/v0.12.8...v0.13.0) (2024-09-22)


### Features

* add jellyfin & emby support. ([375302e](https://github.com/rivenmedia/riven/commit/375302ea761b157178de4383fb6ad9a61e07f1d6))


### Bug Fixes

* mdblist nonetype on imdb_id ([10f1044](https://github.com/rivenmedia/riven/commit/10f1044792356a982c6aa3b07682c418d2fa8550))

## [0.12.8](https://github.com/rivenmedia/riven/compare/v0.12.7...v0.12.8) (2024-09-22)


### Bug Fixes

* fixed type on env var for symlink workers ([5c50cc6](https://github.com/rivenmedia/riven/commit/5c50cc60a086f22bc0bc07dfc54ecb4447e7712d))

## [0.12.7](https://github.com/rivenmedia/riven/compare/v0.12.6...v0.12.7) (2024-09-22)


### Bug Fixes

* lowered symlink max workers to 4 on db init ([0481b98](https://github.com/rivenmedia/riven/commit/0481b982a2c70a1130c66c4d7e01b71dbe7649aa))

## [0.12.6](https://github.com/rivenmedia/riven/compare/v0.12.5...v0.12.6) (2024-09-21)


### Bug Fixes

* remove missing attr ([5625307](https://github.com/rivenmedia/riven/commit/5625307a029bf0d59b6615958dbad2e020afb52e))

## [0.12.5](https://github.com/rivenmedia/riven/compare/v0.12.4...v0.12.5) (2024-09-21)


### Bug Fixes

* corrected rate limit for Torrentio ([540ba52](https://github.com/rivenmedia/riven/commit/540ba528797637e77accb9f66f7e38c58869b9d1))

## [0.12.4](https://github.com/rivenmedia/riven/compare/v0.12.3...v0.12.4) (2024-09-21)


### Bug Fixes

* plex rss startswith error ([9a2a0c1](https://github.com/rivenmedia/riven/commit/9a2a0c14211f68af523af4cdb3c8f742496a7722))
* revert schema validation, this is causing issues. ([12f4a1a](https://github.com/rivenmedia/riven/commit/12f4a1aa7d55210e1e65744c4ee8d8e082f3d68a))

## [0.12.3](https://github.com/rivenmedia/riven/compare/v0.12.2...v0.12.3) (2024-09-21)


### Bug Fixes

* mdblist list item validation fixed ([63fc95b](https://github.com/rivenmedia/riven/commit/63fc95b7ef69cb8ffb6aeadcfa20988d834ca65a))

## [0.12.2](https://github.com/rivenmedia/riven/compare/v0.12.1...v0.12.2) (2024-09-21)


### Bug Fixes

* update api with json schema ([1b7365c](https://github.com/rivenmedia/riven/commit/1b7365c77d3d121b6e7dccea2bd011fabb408aa6))

## [0.12.1](https://github.com/rivenmedia/riven/compare/v0.12.0...v0.12.1) (2024-09-21)


### Bug Fixes

* tweak db reset. fixed issue with mdblist. ([652924e](https://github.com/rivenmedia/riven/commit/652924eb8cf6d82aec90eb514628b3c51849ab98))

## [0.12.0](https://github.com/rivenmedia/riven/compare/v0.11.1...v0.12.0) (2024-09-20)


### Features

* add alias support in parsing when scraping torrents. several other tweaks. ([365f022](https://github.com/rivenmedia/riven/commit/365f02239cbed0f3e441a2e60abee31e78a05553))
* improvements to reset/retry/remove endpoints ([98f9e49](https://github.com/rivenmedia/riven/commit/98f9e49581bf43e3602d8dcb74f14a5bed1d529d))
* move symlink db init to progress bar. added threading to speed it up. needs testing! ([71fb859](https://github.com/rivenmedia/riven/commit/71fb8592528c9b1a60856ed5cedc069a3faf8b2c))
* update RTN to latest ([bbc5ce7](https://github.com/rivenmedia/riven/commit/bbc5ce75487ed87a989253b444f53c71d757f7db))


### Bug Fixes

* add infohash to scraped log msg. added exclude for unreleased to retry lib. ([9491e53](https://github.com/rivenmedia/riven/commit/9491e53045d97585afd57d73523bebe1997a3509))
* add sleep between event retries ([01e71f0](https://github.com/rivenmedia/riven/commit/01e71f021643348dc7dddc4b172cf0ecb548342d))
* add torrent name and infohash to download log. update deps to resolve parsing bugs. ([aecaf37](https://github.com/rivenmedia/riven/commit/aecaf3725075879c16651434fa6add10ef56fcff))
* anime movies not showing in correct dir ([44e0161](https://github.com/rivenmedia/riven/commit/44e0161c3234da3b6d26ce41ecaa50d557b1ff99))
* content services now only output new items that arent in the db. tidied some initial startup logging. ([797778c](https://github.com/rivenmedia/riven/commit/797778ca36095b350ec336900e283a2a70b0a95f))
* fixed bug with upscaled in parsett. update dep ([f3974ef](https://github.com/rivenmedia/riven/commit/f3974efc702fc351ddabfbbb8efa91d57d6b3d2c))
* fixed completed items being added to queue on startup ([d45882f](https://github.com/rivenmedia/riven/commit/d45882f9ec405e9f3ee8423183e0ef38e6e63dd5))
* moved log cleaning to scheduled func. fixed bug with new furiosa movie ([475f934](https://github.com/rivenmedia/riven/commit/475f9345ad40adbbb8e8b2a453cede253f86d2c0))
* movie obj trying to index as show type ([c0e1e2c](https://github.com/rivenmedia/riven/commit/c0e1e2c4a1b1c068a1fe04bfc300a10dea927000))
* ranking wasnt followed by downloader ([578ae8f](https://github.com/rivenmedia/riven/commit/578ae8f88b3865222e6ab6cca6e53ff73273ef12))
* resetting a item would make it unresettable again ([f5c849f](https://github.com/rivenmedia/riven/commit/f5c849f0ccbb7028609221c397991e0f64380df5))
* revert back to old way of retry library ([46a6510](https://github.com/rivenmedia/riven/commit/46a651043a65e5d42ecb8d104dcf7ac477985d18))
* revert item in db check during state processing ([18f22c1](https://github.com/rivenmedia/riven/commit/18f22c1d1cb68ed1d8f8748bba9a63d122cf499d))
* select biggest file for movie caches ([c6f9337](https://github.com/rivenmedia/riven/commit/c6f93375222dc32cc8b06060459be607e17758ba))
* slow api calls due to calculating state for every item ([f5e08f8](https://github.com/rivenmedia/riven/commit/f5e08f8fd506eae2f6f693347e774929edbb24fe))
* throw exception instead of error on plex validation ([17a579e](https://github.com/rivenmedia/riven/commit/17a579e1f129533e337e31990970978976bc7b91))
* tweak logging for db init from symlinks. ([2f15fbd](https://github.com/rivenmedia/riven/commit/2f15fbd938dc70e8c1eb709a4d8debf281d9e2b0))
* unhardcode orionoid limitcount. whoops! ([f7668c6](https://github.com/rivenmedia/riven/commit/f7668c68bd7b787145ce212fb0479705608db191))

## [0.11.1](https://github.com/rivenmedia/riven/compare/v0.11.0...v0.11.1) (2024-08-30)


### Miscellaneous Chores

* release 0.11.1 ([4453a15](https://github.com/rivenmedia/riven/commit/4453a15d7d82edadbac8d9a96941217d09467798))

## [0.11.0](https://github.com/rivenmedia/riven/compare/v0.10.5...v0.11.0) (2024-08-30)


### Features

* "Ongoing" and "Unreleased" states for shows ([6ee4742](https://github.com/rivenmedia/riven/commit/6ee47424fa5878bda99c0b4c57701ff24832af00))
* Removal of Symlinks and Overseerr requests on removal of item from riven. ([276ed79](https://github.com/rivenmedia/riven/commit/276ed79f4374a0812300f78c1de42bae3a019bfd))


### Bug Fixes

* event updates for frontend ([6ee4742](https://github.com/rivenmedia/riven/commit/6ee47424fa5878bda99c0b4c57701ff24832af00))
* get all content from content services (previously only one item was picked) ([6ee4742](https://github.com/rivenmedia/riven/commit/6ee47424fa5878bda99c0b4c57701ff24832af00))
* remove local updater and stop possibility of looping with symlinked state ([6ee4742](https://github.com/rivenmedia/riven/commit/6ee47424fa5878bda99c0b4c57701ff24832af00))
* trakt indexer not picking up shows ([6ee4742](https://github.com/rivenmedia/riven/commit/6ee47424fa5878bda99c0b4c57701ff24832af00))
* trakt indexing was not copying correct item attributes in previous release ([6ee4742](https://github.com/rivenmedia/riven/commit/6ee47424fa5878bda99c0b4c57701ff24832af00))
* updated settings.json variables for opensubtitles ([71012ef](https://github.com/rivenmedia/riven/commit/71012efe405ad2a26420ed331ceeb27ca49e580e))
* validate subtitle providers on init, remove addic7ed and napiprojekt providers ([6ee4742](https://github.com/rivenmedia/riven/commit/6ee47424fa5878bda99c0b4c57701ff24832af00))

## [0.10.5](https://github.com/rivenmedia/riven/compare/v0.10.4...v0.10.5) (2024-08-19)


### Features

* add a subtitle provider (subliminal) ([f96fe54](https://github.com/rivenmedia/riven/commit/f96fe54aa1ff6efe8ffcef161a173b74a7ca81c4))


### Bug Fixes

* address high memory usage ([f96fe54](https://github.com/rivenmedia/riven/commit/f96fe54aa1ff6efe8ffcef161a173b74a7ca81c4))
* various small bug fixes ([f96fe54](https://github.com/rivenmedia/riven/commit/f96fe54aa1ff6efe8ffcef161a173b74a7ca81c4))


### Miscellaneous Chores

* bump version to 0.10.5 ([5c3c39f](https://github.com/rivenmedia/riven/commit/5c3c39f1eafd66e9a20b21a2cdb8215d7f2aebbb))
* release 0.10.4 ([cacbc46](https://github.com/rivenmedia/riven/commit/cacbc46f35096956aab1f77d794942d68d76de16))

## [0.10.4](https://github.com/rivenmedia/riven/compare/v0.10.4...v0.10.4) (2024-08-19)


### Features

* add a subtitle provider (subliminal) ([f96fe54](https://github.com/rivenmedia/riven/commit/f96fe54aa1ff6efe8ffcef161a173b74a7ca81c4))


### Bug Fixes

* address high memory usage ([f96fe54](https://github.com/rivenmedia/riven/commit/f96fe54aa1ff6efe8ffcef161a173b74a7ca81c4))
* various small bug fixes ([f96fe54](https://github.com/rivenmedia/riven/commit/f96fe54aa1ff6efe8ffcef161a173b74a7ca81c4))


### Miscellaneous Chores

* release 0.10.4 ([cacbc46](https://github.com/rivenmedia/riven/commit/cacbc46f35096956aab1f77d794942d68d76de16))

## [0.10.3](https://github.com/rivenmedia/riven/compare/v0.10.2...v0.10.3) (2024-08-17)


### Bug Fixes

* address memory leak by closing SQLAlchemy sessions and add connection pool options ([0ebd38f](https://github.com/rivenmedia/riven/commit/0ebd38fb3802d143b1bd9266f248d34c532d78e7))

## [0.10.2](https://github.com/rivenmedia/riven/compare/v0.10.1...v0.10.2) (2024-08-15)


### Bug Fixes

* correct attribute names in zilean scraper ([6e26304](https://github.com/rivenmedia/riven/commit/6e26304f89cfb5456714d424cf8e6b75c8a4a3bc))

## [0.10.1](https://github.com/rivenmedia/riven/compare/v0.10.0...v0.10.1) (2024-08-11)


### Bug Fixes

* add cascade drop on alembic table ([b110cac](https://github.com/rivenmedia/riven/commit/b110cac68b24a92ee196317b7a4df3a5718d475e))

## [0.10.0](https://github.com/rivenmedia/riven/compare/v0.9.2...v0.10.0) (2024-08-11)


### Features

* release 0.9.3 ([a072821](https://github.com/rivenmedia/riven/commit/a072821c3d1ee82e8580494906881338f30d8691))

## [0.9.2](https://github.com/rivenmedia/riven/compare/v0.9.1...v0.9.2) (2024-07-31)


### Features

* add ignore hash feature ([d8e565f](https://github.com/rivenmedia/riven/commit/d8e565f946e4bb75c6f4fa9736b36c59d3c8aef1))


### Bug Fixes

* moved blacklisting to an attr of item ([989bf8b](https://github.com/rivenmedia/riven/commit/989bf8bc56c0bc7271aa000de454ecaf784b6e3a))
* removed lazy from mapped_column on blacklisted_streams ([aca5a0f](https://github.com/rivenmedia/riven/commit/aca5a0f07e9bea50583efb9fc8f4d093372dbd83))

## [0.9.1](https://github.com/rivenmedia/riven/compare/v0.9.0...v0.9.1) (2024-07-31)


### Bug Fixes

* add libtorrent to docker image ([af88478](https://github.com/rivenmedia/riven/commit/af88478add731a351420595aafb2577bf721d7c0))
* merged changes with db fixes ([f3103b6](https://github.com/rivenmedia/riven/commit/f3103b6f9dda4d078be32ccd5fad09f5d041bbce))


### Documentation

* Update ElfHosted details in README ([#578](https://github.com/rivenmedia/riven/issues/578)) ([6047b96](https://github.com/rivenmedia/riven/commit/6047b96edcbbdd5fcaf2f73ecdba9c6c6f0c93a2))

## [0.9.0](https://github.com/rivenmedia/riven/compare/v0.8.4...v0.9.0) (2024-07-27)


### Features

* add automatic dev builds in pipeline ([d55e061](https://github.com/rivenmedia/riven/commit/d55e06173b3a35de6c0b586fd9aee0216e9455da))


### Bug Fixes

* add alembic reinit to hard reset ([91ba58b](https://github.com/rivenmedia/riven/commit/91ba58bfa24a50759115cd9e7190f81b7ddb58fe))
* add extra logging to track issue. added mutex to add_to_running ([87c3241](https://github.com/rivenmedia/riven/commit/87c324189a1dd78fed0b06e502e10eba4ae1db58))
* add hard reset to cli ([e3366a6](https://github.com/rivenmedia/riven/commit/e3366a630e0b2774cded15e7197187712e9561a4))
* add parent object into stream ([16c1ceb](https://github.com/rivenmedia/riven/commit/16c1ceb3bd071be501d4436ba29e8ba90820c588))
* include stream in db, rework blacklisting ([03c6023](https://github.com/rivenmedia/riven/commit/03c602362ac07122cd5e0153226a7136b1eb330a))
* plex watchlist updated to work with new api changes. added db guards. improved trakt id detection. changed rd blacklisting to only blacklist on movie/episode items or on empty rd cache ([ce074b3](https://github.com/rivenmedia/riven/commit/ce074b3268f075365ad406af4cf629d1715458ec))
* remove state logging where state is not available ([76fdd89](https://github.com/rivenmedia/riven/commit/76fdd8949f0c9620ad421c8b870e518823fcff04))
* tidied push_event_queue. this func has been causing looping issues we're seeing. ([5c7943d](https://github.com/rivenmedia/riven/commit/5c7943d8b9255f49da01834c39cc901c401507c9))
* update rollback ([e57d06c](https://github.com/rivenmedia/riven/commit/e57d06c4966b3e0178a56bfdce848872abf8b81a))
* wrong symlink count at startup. corrected post symlink handling ([cbe9012](https://github.com/rivenmedia/riven/commit/cbe901260eeaa2465b93708134e715297ee0d998))

## [0.8.4](https://github.com/rivenmedia/riven/compare/v0.8.3...v0.8.4) (2024-07-25)


### Bug Fixes

* Release 0.8.4 ([266cf0c](https://github.com/rivenmedia/riven/commit/266cf0cb455354d54edcb2e47ffc632f6c8e6b7b))
* tweaked comet scraper. removed poetry venv from entrypoint. ([32be8fc](https://github.com/rivenmedia/riven/commit/32be8fc174eca148c2577a3941005da41e7f8513))

## [0.8.3](https://github.com/rivenmedia/riven/compare/v0.8.2...v0.8.3) (2024-07-25)


### Miscellaneous Chores

* release 0.8.3 ([66085da](https://github.com/rivenmedia/riven/commit/66085da71a86f507d09cf21df121a24a2b2a0537))

## [0.8.2](https://github.com/rivenmedia/riven/compare/v0.8.1...v0.8.2) (2024-07-24)


### Bug Fixes

* api port back to 8080 ([6a7cf4f](https://github.com/rivenmedia/riven/commit/6a7cf4fb16fc39142ab613afa05afca64908bfca))

## [0.8.1](https://github.com/rivenmedia/riven/compare/v0.8.0...v0.8.1) (2024-07-24)


### Bug Fixes

* moved poetry files to root workdir ([a0eb41b](https://github.com/rivenmedia/riven/commit/a0eb41b7aa93a635deaf04a56f57a0201c91d418))
* revert appendleft on push_event_queue ([8becb59](https://github.com/rivenmedia/riven/commit/8becb5923b1ef103ddd4cb76f59778b7c1f2269f))

## 0.8.0 (2024-07-24)


### ⚠ BREAKING CHANGES

* add BACKEND_URL environment variable to support for custom backend URL ([#518](https://github.com/rivenmedia/riven/issues/518))

### Features

* add BACKEND_URL environment variable to support for custom backend URL ([#518](https://github.com/rivenmedia/riven/issues/518)) ([e48ee93](https://github.com/rivenmedia/riven/commit/e48ee932823ad38732533ebaeb3de6937d416354))
* add changelog. add version.txt ([#562](https://github.com/rivenmedia/riven/issues/562)) ([14eff8d](https://github.com/rivenmedia/riven/commit/14eff8d7c01f57f2659eddf4c619d30690b23001))
* Add endpoint to manually request items ([#551](https://github.com/rivenmedia/riven/issues/551)) ([652671e](https://github.com/rivenmedia/riven/commit/652671e15379846700ec1f1c86651a6c1463f5b9))
* add lazy loading for images in statistics and home pages ([#502](https://github.com/rivenmedia/riven/issues/502)) ([fadab73](https://github.com/rivenmedia/riven/commit/fadab73b6e8b3d9e6453f64e25a480b0f299a24a))
* add support for mdblist urls ([#402](https://github.com/rivenmedia/riven/issues/402)) ([282eb35](https://github.com/rivenmedia/riven/commit/282eb3565b213c52aea66a597092e998e27708fa))
* add top rated section ([#505](https://github.com/rivenmedia/riven/issues/505)) ([5ef689b](https://github.com/rivenmedia/riven/commit/5ef689bebc70d2fbe71485f876698a37a09083be))
* added content settings and other minor improvements ([#88](https://github.com/rivenmedia/riven/issues/88)) ([f3444cc](https://github.com/rivenmedia/riven/commit/f3444ccfadeb5e0375f9331968d81bf079a0fcd3))
* added tmdb api support ([#410](https://github.com/rivenmedia/riven/issues/410)) ([adc4e9a](https://github.com/rivenmedia/riven/commit/adc4e9a0622b2cf4deff5dc8daed56e4b03c0d5f))
* enforce conventional commits ([5ffddc1](https://github.com/rivenmedia/riven/commit/5ffddc106a42dea5d406f7ae1a6bcd887cddcab0))
* finish up trakt integration ([#333](https://github.com/rivenmedia/riven/issues/333)) ([5ca02a4](https://github.com/rivenmedia/riven/commit/5ca02a48fd22daff35230e5ed49cba5f7ee88efe))
* fixed size of command palette on large device ([#98](https://github.com/rivenmedia/riven/issues/98)) ([c3326dd](https://github.com/rivenmedia/riven/commit/c3326dd92da82c196416ce6e8d45a53601b05a3d))
* formatted using black & prettier (in frontend) and moved to crlf ([#51](https://github.com/rivenmedia/riven/issues/51)) ([315f310](https://github.com/rivenmedia/riven/commit/315f31096569e72e6cc3080f32b3e1e63bc26817))
* frontend and backend improvements ([#197](https://github.com/rivenmedia/riven/issues/197)) ([080d02c](https://github.com/rivenmedia/riven/commit/080d02cf465456d230528b0b9b2aef94f071595e))
* frontend backend and ui improvements ([#358](https://github.com/rivenmedia/riven/issues/358)) ([8a9e941](https://github.com/rivenmedia/riven/commit/8a9e941f4fd92e80c1093a74e562e46c80201a3e))
* frontend fixes and improvements ([#29](https://github.com/rivenmedia/riven/issues/29)) ([fd19f8a](https://github.com/rivenmedia/riven/commit/fd19f8a8c599d5f0ddc50704b01d926255a5b1ca))
* frontend improvements ([#158](https://github.com/rivenmedia/riven/issues/158)) ([1e714bf](https://github.com/rivenmedia/riven/commit/1e714bfcddb3fc97133d47060be31df2f5bff00e))
* frontend improvements ([#159](https://github.com/rivenmedia/riven/issues/159)) ([b6c2699](https://github.com/rivenmedia/riven/commit/b6c269999e2883c50630a2c1690c93b323045156))
* frontend improvements ([#16](https://github.com/rivenmedia/riven/issues/16)) ([d958a4b](https://github.com/rivenmedia/riven/commit/d958a4bae419d9245d1f983f9566375e5e1983a0))
* frontend improvements ([#50](https://github.com/rivenmedia/riven/issues/50)) ([ffec1c4](https://github.com/rivenmedia/riven/commit/ffec1c4766f423392910830bf0c7be9962eb9530))
* frontend improvements,, added settings! ([#86](https://github.com/rivenmedia/riven/issues/86)) ([2641de0](https://github.com/rivenmedia/riven/commit/2641de0f39eab2debe0b5fb998545f153280a24d))
* frontend rewrite to sveltekit with basic features ([#13](https://github.com/rivenmedia/riven/issues/13)) ([8c519d7](https://github.com/rivenmedia/riven/commit/8c519d7b2a39af4cceb0352c46024475d90d645e))
* improved frontend ui ([#195](https://github.com/rivenmedia/riven/issues/195)) ([77e7ad7](https://github.com/rivenmedia/riven/commit/77e7ad7309f4775f24aad49b6a904e8c7f08e38e))
* improved ui ([#422](https://github.com/rivenmedia/riven/issues/422)) ([71e6365](https://github.com/rivenmedia/riven/commit/71e6365d1c96d224e2e946040f41901f13abb4c0))
* Listrr Support Added ([#136](https://github.com/rivenmedia/riven/issues/136)) ([943b098](https://github.com/rivenmedia/riven/commit/943b098f396426c67848f28f2ad226e8f055fb8b))


### Bug Fixes

* add BACKEND_URL arg to avoid build error ([#519](https://github.com/rivenmedia/riven/issues/519)) ([b7309c4](https://github.com/rivenmedia/riven/commit/b7309c4916a330356d429afb6a1e20cff56eebcc))
* add BACKEND_URL arg to avoid build error ([#520](https://github.com/rivenmedia/riven/issues/520)) ([ffad7e3](https://github.com/rivenmedia/riven/commit/ffad7e31d493f4306d4d8f33bb7afd1d780a76d9))
* add new settings changes to frontend ([#416](https://github.com/rivenmedia/riven/issues/416)) ([38c1b75](https://github.com/rivenmedia/riven/commit/38c1b751eae37cec489c18bcf0a531ec23ee2a05))
* add try-catch to submit_job for runtime errors ([d09f512](https://github.com/rivenmedia/riven/commit/d09f512a1667a73cb63193eb29d7a4bf9fc1fed5))
* change mdblist str to int ([#382](https://github.com/rivenmedia/riven/issues/382)) ([b88c475](https://github.com/rivenmedia/riven/commit/b88c475459c140bd9b5ae95cdd1583c41dee94f9))
* change Path objs to str ([#389](https://github.com/rivenmedia/riven/issues/389)) ([41bc74e](https://github.com/rivenmedia/riven/commit/41bc74e4fdb1f03dd988923b82dec19985c9b1e1))
* change version filename in dockerfile ([5bf802d](https://github.com/rivenmedia/riven/commit/5bf802d399516633ec4683f4940ad3b649038386))
* comet validation needed is_ok on response instead of ok ([#557](https://github.com/rivenmedia/riven/issues/557)) ([5f8d8c4](https://github.com/rivenmedia/riven/commit/5f8d8c42a8d02f586121da072697d40c8e5313ad))
* continue instead of exit on failed to enhance metadata ([#560](https://github.com/rivenmedia/riven/issues/560)) ([657068f](https://github.com/rivenmedia/riven/commit/657068f8e1c4e241d096eaadd52e850eafb27aba))
* convert str to path first ([#388](https://github.com/rivenmedia/riven/issues/388)) ([2944bf0](https://github.com/rivenmedia/riven/commit/2944bf07398972e3271e98cabcb64febd828addc))
* correct parsing of external id's ([#163](https://github.com/rivenmedia/riven/issues/163)) ([b155e60](https://github.com/rivenmedia/riven/commit/b155e606ffbb130b1df4ad15246ca74bad490699))
* crash on failed metadata enhancement ([88b7f0b](https://github.com/rivenmedia/riven/commit/88b7f0b98c1df574a06fd43cdbaaed50a69a0dc9))
* disable ruff in ci ([5ffddc1](https://github.com/rivenmedia/riven/commit/5ffddc106a42dea5d406f7ae1a6bcd887cddcab0))
* docker metadata from release please ([08b7144](https://github.com/rivenmedia/riven/commit/08b7144bb319986185d3cb1975dbef77a9945690))
* docker metadata from release please ([e48659f](https://github.com/rivenmedia/riven/commit/e48659ff574f7caf6ab37c7d2a035c4bbe4edf01))
* episode attr error when checking Show type ([#387](https://github.com/rivenmedia/riven/issues/387)) ([3e0a575](https://github.com/rivenmedia/riven/commit/3e0a5758910adc4b02d90bb2839f77ec3e6f6d3f))
* fix around 200 ruff errors ([d30679d](https://github.com/rivenmedia/riven/commit/d30679d9adcfd41f751349328f658187a8285072))
* fix around 200 ruff errors ([a73fbfd](https://github.com/rivenmedia/riven/commit/a73fbfd6a6f0e1464cf05e55492c3b69876363c0))
* fixed about page github errors and other minor improvements ([#347](https://github.com/rivenmedia/riven/issues/347)) ([0c87f47](https://github.com/rivenmedia/riven/commit/0c87f47bbbe69de33c7bab9bdecc61d845f597fa))
* fixed the errors in frontend to make it working, still some changes and rewrite needed for improvements ([#346](https://github.com/rivenmedia/riven/issues/346)) ([03cd45c](https://github.com/rivenmedia/riven/commit/03cd45c2cfe4f04d49f2bea754a5a641c68ba9f2))
* handle bad quality manually in parser ([#145](https://github.com/rivenmedia/riven/issues/145)) ([6101511](https://github.com/rivenmedia/riven/commit/6101511b2589b7731025052db403b2c0adfd0376))
* lower the z index and increase z index of header ([#504](https://github.com/rivenmedia/riven/issues/504)) ([41e2c71](https://github.com/rivenmedia/riven/commit/41e2c716db8e0ead3291e7f71fca9f20dd99ca94))
* min/max filesize being returned undefined ([fadab73](https://github.com/rivenmedia/riven/commit/fadab73b6e8b3d9e6453f64e25a480b0f299a24a))
* minor fix to hooks.server.ts ([#355](https://github.com/rivenmedia/riven/issues/355)) ([8edb0ce](https://github.com/rivenmedia/riven/commit/8edb0ce766dc5079b0f6ede269e7e2b2461f1d0d))
* minor ui improvements ([#503](https://github.com/rivenmedia/riven/issues/503)) ([8085f15](https://github.com/rivenmedia/riven/commit/8085f15d424ca671b1f0293fbda70559682c5923))
* remove frontend ci ([#552](https://github.com/rivenmedia/riven/issues/552)) ([eeb2d00](https://github.com/rivenmedia/riven/commit/eeb2d00610e2f4f7f3c1cfeb3922600fb645739a))
* revert trakt/item modules back to 0.7.4 ([864535b](https://github.com/rivenmedia/riven/commit/864535b01dc790142e21284d24f71335dd116e38))
* RTN import incorrect after updating package ([#415](https://github.com/rivenmedia/riven/issues/415)) ([f2b86e0](https://github.com/rivenmedia/riven/commit/f2b86e08d73479addf7bada77b23c8cfd72752a3))
* switch to dynamic private env ([#522](https://github.com/rivenmedia/riven/issues/522)) ([eb8d3d0](https://github.com/rivenmedia/riven/commit/eb8d3d0a9010a9389d68dff8c4dd9cbdd6b71944))
* switch to dynamic private env ([#523](https://github.com/rivenmedia/riven/issues/523)) ([0355e64](https://github.com/rivenmedia/riven/commit/0355e6485c6e43f66a04165a85a890aaf1d8c0c3))
* text color on light theme ([#506](https://github.com/rivenmedia/riven/issues/506)) ([5379784](https://github.com/rivenmedia/riven/commit/5379784e7f84f97955fc4728cdb3301919c6f0ac))
* tidy parser. add lint/test to makefile. ([#241](https://github.com/rivenmedia/riven/issues/241)) ([bd82b23](https://github.com/rivenmedia/riven/commit/bd82b2392330da31e443e66e780b01bc26f3a60d))
* update packages ([15df41d](https://github.com/rivenmedia/riven/commit/15df41d3d30a03f9371bf90f99eedc96b32f41c7))
* validate rd user data and updater settings on startup ([6016c54](https://github.com/rivenmedia/riven/commit/6016c54e1518a850102b6d09c6b51b3cef721a2d))
* versioning to come from pyproject.toml ([d30679d](https://github.com/rivenmedia/riven/commit/d30679d9adcfd41f751349328f658187a8285072))


### Documentation

* minor improvements ([#160](https://github.com/rivenmedia/riven/issues/160)) ([0d0a12f](https://github.com/rivenmedia/riven/commit/0d0a12f5516254acd8be81fb97cd7694e9010d21))
* minor improvements ([#161](https://github.com/rivenmedia/riven/issues/161)) ([2ad7986](https://github.com/rivenmedia/riven/commit/2ad79866e93336f2977fa1d6762bc867a26a1571))
* minor improvements ([#162](https://github.com/rivenmedia/riven/issues/162)) ([bac8284](https://github.com/rivenmedia/riven/commit/bac8284f38f1cbe7e1d1b05dd486ba7eae68d5b2))


### Miscellaneous Chores

* release 0.8.0 ([091d0bc](https://github.com/rivenmedia/riven/commit/091d0bc13dad19dbbf4b3e8d870458e3cddcf246))
