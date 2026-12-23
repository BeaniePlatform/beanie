# Licensing

Beanie 3.0 (including prereleases such as `3.0.0b1`) and later are source-available under the **Business Source License 1.1 (BSL 1.1)**, issued by **Beanie Platform LLC**. Third-party components retain their respective licenses as listed in [`NOTICE`](https://github.com/BeaniePlatform/beanie/blob/main/NOTICE). This page provides a plain-English summary. The [`LICENSE`](https://github.com/BeaniePlatform/beanie/blob/main/LICENSE) file accompanying each release governs its use.

!!! info "Additional Use Grant thresholds (SPDX: `BUSL-1.1`)"
    - **Annual gross revenue:** **< USD 10,000,000** - strictly less than USD 10,000,000, including affiliates.
    - **Employees and contractors:** **< 250** - strictly fewer than 250 employees and contractors combined, including affiliates.

    Both conditions are required for free production use under the Additional Use Grant. If either threshold is reached, a commercial license is required for production use while BSL applies.

## Overview

| Use case | License requirement |
| :--- | :--- |
| Development, testing, CI and evaluation | Free for everyone |
| Production use below both thresholds | Free - no registration or license key required |
| Production use at or above either threshold | Commercial license required |
| Versions that have reached their Change Date | `GPL-2.0-or-later` |

## Frequently Asked Questions

### What counts as non-production use?

As illustrative examples of how we interpret non-production use: examples include local development, automated testing, CI pipelines, evaluation, proofs of concept, benchmarking, and learning, provided these activities do not serve live users or process live business workloads. Non-production use is free for everyone, regardless of organization size.

### Can I use Beanie in a commercial SaaS product?

Yes. You can use Beanie in commercial applications, including SaaS products, free of charge in production if you meet the Additional Use Grant requirements.

### What happens if my company grows beyond the free-use thresholds?

If your organization no longer meets the free production-use requirements, contact [licensing@beanie.one](mailto:licensing@beanie.one) to obtain a commercial license for continued production use.

### How are Affiliates, contractors, and corporate acquisitions counted?

This section is non-binding plain-English guidance; the applicable `LICENSE` file governs:

- **Affiliates:** For purposes of this non-binding guidance, we generally understand affiliates to include entities that directly or indirectly control, are controlled by, or are under common control with your organization. Revenue and headcount are considered across your organization and its affiliates.
- **Contractors:** Headcount includes employees and active contractors combined across your organization and its affiliates.
- **Corporate acquisitions:** Eligibility should be reassessed following an acquisition, merger, or change of control, taking into account the resulting organization and its affiliates. If the resulting organization meets or exceeds either threshold, contact [licensing@beanie.one](mailto:licensing@beanie.one) for a commercial license.

### How is annual gross revenue calculated?

For the purposes of this guidance, annual gross revenue generally refers to the organization's gross revenue, including its affiliates, for its most recently completed fiscal year, before deduction of expenses. This explanation is non-binding; the applicable `LICENSE` governs.

### How is revenue in other currencies calculated?

For revenue reported in currencies other than USD, we generally use the average exchange rate for the relevant reporting period, as published by a recognized central bank or other reputable financial data provider. This explanation is non-binding; the applicable `LICENSE` governs.

### What if my organization has not yet completed its first fiscal year?

For newly established organizations that have not yet completed their first fiscal year, we generally consider actual gross revenue generated since formation, without annualizing or projecting future revenue. Revenue from affiliates must still be included when assessing eligibility. Once the first fiscal year is completed, the standard fiscal-year guidance applies. This explanation is non-binding; the applicable `LICENSE` governs.

### What about individual developers, personal projects, freelancers, and solo founders?

Non-production personal projects and learning are free for everyone under BSL 1.1. For production use, the Additional Use Grant applies based on Your organization (including its affiliates) meeting both thresholds (less than USD 10,000,000 in annual gross revenue and fewer than 250 employees and contractors). Solo founders and freelancers operating a business below both thresholds qualify under the grant. If you build software for a client, the client's organization (including its affiliates) determines eligibility for their production use.

### When does Beanie become open source?

Each version transitions to **GNU General Public License, Version 2.0 or later (`GPL-2.0-or-later`)** on the Change Date specified in its accompanying `LICENSE` or the fourth anniversary of its first public distribution under BSL 1.1, whichever comes first. Our current release policy sets a three-year Change Date for new releases. Once a version transitions to `GPL-2.0-or-later`, the BSL production-use restrictions no longer apply to that version. Conversion happens independently for each version and does not automatically apply to newer releases.

### Can I use Beanie in an open-source project?

Yes. You may develop and publish software that depends on Beanie, subject to license compatibility. Each organization running Beanie in production must independently meet the Additional Use Grant requirements or obtain a commercial license. Redistribution of Beanie itself remains subject to its applicable license.

### Are there special terms for nonprofits and educational institutions?

Nonprofits and educational institutions may use Beanie under the same free-use conditions as other organizations. For additional permissions, contact [licensing@beanie.one](mailto:licensing@beanie.one).

### What happened to Beanie 2?

Beanie 2.x and earlier Apache-licensed releases retain their existing Apache License 2.0 terms. Beanie 3.x, including alpha, beta and release candidate versions, is distributed under the Business Source License 1.1, subject to applicable third-party licenses.

### Does Beanie collect usage telemetry or perform online license checks?

No. Beanie does not send usage telemetry or perform online license checks. Commercial licensing works offline: commercial customers receive a signed offline Ed25519 certificate issued by Beanie Platform LLC for local cryptographic verification and compliance records.

## Need a commercial license?

For production use at or above either threshold, or for custom licensing questions, contact Beanie Platform LLC at [licensing@beanie.one](mailto:licensing@beanie.one?subject=Beanie%20Commercial%20License).

## Scope and Third-Party Notices

BSL 1.1 applies to all of Beanie 3 (source code, Rust core, documentation, and tests). Third-party assets bundled in the wheel (such as htmx, Inter, JetBrains Mono, and Lucide icons) and their licenses are listed in the repository root [`NOTICE`](https://github.com/BeaniePlatform/beanie/blob/main/NOTICE) file.
