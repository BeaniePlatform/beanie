# Licensing

Beanie 3.0 and later are source-available under the **Business Source License 1.1 (BSL 1.1)**, issued by **Beanie Platform LLC**. This page provides a plain-English summary. The [`LICENSE`](https://github.com/BeaniePlatform/beanie/blob/main/LICENSE) file accompanying each release governs its use.

!!! info "Additional Use Grant thresholds (SPDX: `BUSL-1.1`)"
    - **Annual gross revenue:** **< USD 10M** — strictly less than USD 10,000,000, including affiliates.
    - **Employees and contractors:** **< 250** — strictly fewer than 250 combined, including affiliates.

    Both conditions must be satisfied for free production use under the Additional Use Grant.

## Overview

| Use case | License requirement |
| :--- | :--- |
| Development, testing, CI and evaluation | Free for everyone |
| Production use below both thresholds | Free — no registration or license key required |
| Production use at or above either threshold | Commercial license required |
| Versions that have reached their Change Date | `GPL-2.0-or-later` |

## Frequently Asked Questions

### What counts as non-production use?

As illustrative examples of how we interpret non-production use: examples include local development, automated testing, CI pipelines, evaluation, proofs of concept, benchmarking, and learning, provided these activities do not serve live users or process live business workloads. Non-production use is free for everyone, regardless of organization size.

### Can I use Beanie in a commercial SaaS product?

Yes. You can use Beanie in commercial applications, including SaaS products, free of charge in production if you meet the Additional Use Grant requirements.

### What happens if my company grows beyond the free-use thresholds?

If your organization no longer meets the free production-use requirements, contact [licensing@beanie.one](mailto:licensing@beanie.one) to obtain a commercial license for continued production use.

### What about individual developers, personal projects, freelancers, and solo founders?

Non-production personal projects and learning are free for everyone under BSL 1.1. For production use, the Additional Use Grant applies based on Your organization (including its affiliates) meeting both thresholds (less than USD 10,000,000 in annual gross revenue and fewer than 250 employees and contractors). Solo founders and freelancers operating a business below both thresholds qualify under the grant. If you build software for a client, the client's organization (including its affiliates) determines eligibility for their production use.

### When does Beanie become open source?

Each released version of Beanie converts to **GNU General Public License, Version 2.0 or later (`GPL-2.0-or-later`)** on the Change Date stated in its `LICENSE` file (three years from release) or on the fourth anniversary of the first publicly available distribution of that specific version under BSL, whichever comes first. Once a version transitions to `GPL-2.0-or-later`, the BSL production-use restrictions no longer apply to that version. Conversion happens independently for each version and does not automatically apply to newer releases.

### Can I use Beanie in an open-source project?

Yes. You may develop and publish software that depends on Beanie, subject to license compatibility. Each organization running Beanie in production must independently meet the Additional Use Grant requirements or obtain a commercial license. Redistribution of Beanie itself remains subject to its applicable license.

### Are there special terms for nonprofits and educational institutions?

Nonprofits and educational institutions may use Beanie under the same free-use conditions as other organizations. For additional permissions, contact [licensing@beanie.one](mailto:licensing@beanie.one).

### What happened to Beanie 2?

Beanie 2 (`v2` branch) and all previously Apache-licensed releases before 3.0 retain their existing Apache License 2.0 licensing. Nothing changes for them.

### Does Beanie collect usage telemetry or perform online license checks?

No. Beanie does not send usage telemetry or perform online license checks. Commercial licensing works offline: commercial customers receive a signed offline Ed25519 certificate issued by Beanie Platform LLC for local cryptographic verification and compliance records.

## Need a commercial license?

For production use at or above either threshold, or for custom licensing questions, contact Beanie Platform LLC at [licensing@beanie.one](mailto:licensing@beanie.one?subject=Beanie%20Commercial%20License).

## Scope and Third-Party Notices

BSL 1.1 applies to all of Beanie 3 (source code, Rust core, documentation, and tests). Third-party assets bundled in the wheel (such as htmx, Inter, JetBrains Mono, and Lucide icons) and their licenses are listed in the repository root [`NOTICE`](https://github.com/BeaniePlatform/beanie/blob/main/NOTICE) file.
