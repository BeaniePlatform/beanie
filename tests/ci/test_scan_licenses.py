"""The license scanner of the dependencies (BEANI-1937): scripts/scan_licenses.py.

The policy is data: scripts/licenses/license-policy.toml (decision 116 A of
Roman, from the answer of the Lawyer) and
scripts/licenses/license-exceptions.toml (signed by the Lawyer or Roman; agents
do not add to it). The scanner fails on a license of the deny
list and on UNKNOWN, warns on "needs a decision", and a license of a package
that changed between two builds is a failure.
"""

import dataclasses
import datetime
import hashlib
import json
import subprocess
import sys
import textwrap
import tomllib

import pytest

from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script

ROOT = REPOSITORY
SCRIPT = ROOT / "scripts" / "scan_licenses.py"
POLICY_FILE = ROOT / "scripts" / "licenses" / "license-policy.toml"
EXCEPTIONS_FILE = ROOT / "scripts" / "licenses" / "license-exceptions.toml"
TODAY = datetime.date(2026, 12, 2)

# What Roman approved on 2026-12-02: question 116 A (the starting policy, from
# the answer of the Lawyer, point 2) and question 548 (the changes of the
# Lawyer: MPL-2.0 as a class, Unicode-3.0, Unicode-DFS-2016 and
# Apache-2.0 WITH LLVM-exception for the Rust core).
APPROVED_ALLOW = {
    "MIT",
    "MIT-0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "0BSD",
    "ISC",
    "Apache-2.0",
    "PSF-2.0",
    "Python-2.0",
    "Zlib",
    "Unlicense",
    "BlueOak-1.0.0",
    "CC0-1.0",
    "OFL-1.1",
    "MPL-2.0",
    "Unicode-3.0",
    "Unicode-DFS-2016",
    "Apache-2.0 WITH LLVM-exception",
}
APPROVED_DENY = {
    "GPL-2.0*",
    "GPL-3.0*",
    "AGPL-*",
    "SSPL-*",
    "Commons-Clause*",
    "Elastic-2.0",
    "BUSL-*",
    "Polyform-*",
    "PolyForm-*",
    "CC-BY-NC*",
    "CC-BY-SA-*",
    "JSON",
    "LicenseRef-Proprietary",
}
APPROVED_REVIEW = {
    "LGPL-2.1*",
    "LGPL-3.0*",
    "EPL-2.0*",
    "CDDL-*",
    "CC-BY-4.0",
    "BSD-4-Clause",
    "WTFPL",
    "Sleepycat",
}


@pytest.fixture(scope="module")
def scan():
    with loaded_script("scan_licenses", SCRIPT) as module:
        yield module


@pytest.fixture(scope="module")
def policy(scan):
    return scan.load_policy(POLICY_FILE)


def record(
    scan,
    name="pkg",
    version="1.0",
    expression=None,
    field=None,
    classes=(),
    top=(),
):
    return scan.Dist(
        name=name,
        version=version,
        expression=expression,
        license_field=field,
        classifiers=tuple(classes),
        top_level=tuple(top),
    )


def rows_of(scan, policy, dists, exceptions=(), profile="runtime", **options):
    return {
        row.name: row
        for row in scan.evaluate(
            dists, policy, list(exceptions), profile, TODAY, **options
        )
    }


def exception_text(**changes):
    values = {
        "package": "pkg",
        "versions": ">=1,<2",
        "spdx": "LGPL-3.0-only",
        "where": "test extra, imported by the tests only",
        "reason": "dynamic import, not shipped",
        "approved_by": "Lawyer",
        "date": "2026-12-02",
        "review_by": "2027-06-01",
        "license_url": "https://github.com/example/pkg/blob/v1.5/LICENSE",
        "license_sha256": "0" * 64,
        "read_on": "2026-12-02",
        "template_spdx": "LGPL-3.0-only",
        "matches_pypi": "yes",
    }
    values.update(changes)
    lines = ["[[exception]]"]
    lines += [f'{key} = "{value}"' for key, value in values.items()]
    return "\n".join(lines) + "\n"


def exceptions_from(scan, tmp_path, text):
    path = tmp_path / "license-exceptions.toml"
    path.write_text(text, encoding="utf-8")
    return scan.load_exceptions(path, policy=scan.load_policy(POLICY_FILE))


def make_dist(root, name, version, **metadata):
    folder = root / f"{name}-{version}.dist-info"
    folder.mkdir(parents=True)
    lines = ["Metadata-Version: 2.4", f"Name: {name}", f"Version: {version}"]
    for key, value in metadata.items():
        lines.append(f"{key.replace('_', '-')}: {value}")
    (folder / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ----------------------------------------------------------------- the data


def test_the_policy_is_what_roman_approved(policy):
    assert set(policy.allow) == APPROVED_ALLOW
    assert set(policy.deny) == APPROVED_DENY
    assert set(policy.review) == APPROVED_REVIEW


def test_a_license_is_in_one_list_only(scan, policy):
    for allowed in policy.allow:
        assert scan.classify(allowed, policy, "runtime") == "allow"
    for pattern in policy.deny + policy.review:
        assert pattern not in policy.allow


def test_the_policy_names_who_may_sign_an_exception(policy):
    assert policy.approvers == ("Lawyer", "Roman")
    assert policy.trusted_sources == ("license-expression", "license-field")
    assert policy.pending_sources == ("classifier",)
    assert policy.pending_days == 30


def test_the_real_exceptions_file_is_valid_and_signed(scan, policy):
    found = scan.load_exceptions(EXCEPTIONS_FILE, policy=policy)
    for item in found:
        assert item.approved_by in policy.approvers
    data = tomllib.loads(EXCEPTIONS_FILE.read_text(encoding="utf-8"))
    assert set(data) <= {"exception"}


# ------------------------------------------------------------ classification


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("MIT", "allow"),
        ("Apache-2.0", "allow"),
        ("MIT OR GPL-3.0-only", "allow"),
        ("GPL-3.0-only OR MIT", "allow"),
        ("(MIT OR Apache-2.0)", "allow"),
        ("Apache-2.0 WITH LLVM-exception", "allow"),
        ("Apache-2.0 AND MIT", "allow"),
        ("BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0", "allow"),
        ("MPL-2.0 AND (Apache-2.0 OR MIT)", "allow"),
        ("MIT AND LGPL-3.0-only", "review"),
        ("MIT AND Some-Rare-License-1.0", "review"),
        ("Unicode-3.0", "allow"),
        ("Unicode-DFS-2016", "allow"),
        ("MIT AND GPL-3.0-only", "deny"),
        ("GPL-3.0-only", "deny"),
        ("GPL-3.0-or-later", "deny"),
        ("GPL-3.0+", "deny"),
        ("GPL-2.0-only", "deny"),
        ("AGPL-3.0-or-later", "deny"),
        ("SSPL-1.0", "deny"),
        ("Elastic-2.0", "deny"),
        ("CC-BY-NC-4.0", "deny"),
        ("CC-BY-SA-4.0", "deny"),
        ("JSON", "deny"),
        ("LicenseRef-Proprietary", "deny"),
        ("GPL-3.0-only WITH Classpath-exception-2.0", "deny"),
        ("LGPL-3.0-only", "review"),
        ("LGPL-2.1-or-later", "review"),
        ("MPL-2.0", "allow"),
        ("EPL-2.0", "review"),
        ("CC-BY-4.0", "review"),
        ("WTFPL", "review"),
        ("Some-Rare-License-1.0", "review"),
        ("LicenseRef-Something-Else", "unknown"),
        ("not a license", "unknown"),
        ("", "unknown"),
    ],
)
def test_an_expression_is_allowed_denied_or_needs_a_decision(
    scan, policy, expression, expected
):
    assert scan.classify(expression, policy, "runtime") == expected


def test_the_case_of_an_identifier_does_not_matter(scan, policy):
    assert scan.classify("mit", policy, "runtime") == "allow"
    assert scan.classify("gpl-3.0-only", policy, "runtime") == "deny"


def test_tools_may_use_a_copyleft_utility_but_never_agpl_or_sspl(scan, policy):
    assert scan.classify("GPL-3.0-only", policy, "tools") == "review"
    assert scan.classify("GPL-2.0-or-later", policy, "tools") == "review"
    assert scan.classify("AGPL-3.0-only", policy, "tools") == "deny"
    assert scan.classify("SSPL-1.0", policy, "tools") == "deny"
    assert scan.classify("LicenseRef-Proprietary", policy, "tools") == "deny"
    # the others only warn in the profile tools
    assert scan.classify("CC-BY-NC-4.0", policy, "tools") == "review"
    assert scan.classify("Elastic-2.0", policy, "tools") == "review"


def test_a_profile_that_does_not_exist_is_refused(scan, policy):
    with pytest.raises(scan.LicenseScanError, match="profile"):
        scan.classify("MIT", policy, "everything")


# ------------------------------------------------------------- the metadata


def test_the_expression_of_the_metadata_is_the_license(scan, policy):
    found = scan.license_of(
        record(scan, expression="MIT", field="whatever"), policy
    )
    assert found == ("MIT", "license-expression")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("MIT License", "MIT"),
        ("MIT", "MIT"),
        ("Apache 2.0", "Apache-2.0"),
        ("Apache Software License", "Apache-2.0"),
        ("BSD-3-Clause", "BSD-3-Clause"),
        ("3-Clause BSD License", "BSD-3-Clause"),
        ("GNU General Public License v3 (GPLv3)", "GPL-3.0-only"),
        ("Proprietary", "LicenseRef-Proprietary"),
    ],
)
def test_a_short_license_field_is_read_by_the_list_of_names(
    scan, policy, text, expected
):
    found = scan.license_of(record(scan, field=text), policy)
    assert found == (expected, "license-field")


def test_a_license_only_in_the_classifiers_waits_for_a_review(scan, policy):
    found = scan.license_of(
        record(scan, classes=["License :: OSI Approved :: MIT License"]),
        policy,
    )
    assert found == ("MIT", "classifier")
    rows = rows_of(
        scan,
        policy,
        [record(scan, classes=["License :: OSI Approved :: MIT License"])],
    )
    assert rows["pkg"].status == "pending"
    assert "classifier" in rows["pkg"].reason


def test_a_whole_license_text_in_the_field_is_unknown(scan, policy):
    text = "Permission is hereby granted,\nfree of charge, to any person\n" * 4
    assert scan.license_of(record(scan, field=text), policy) == (None, "none")


def test_a_package_without_any_license_is_unknown(scan, policy):
    assert scan.license_of(record(scan), policy) == (None, "none")
    rows = rows_of(scan, policy, [record(scan)])
    assert rows["pkg"].status == "fail"
    assert rows["pkg"].license == "UNKNOWN"


# ------------------------------------------------- the texts a package ships

# The texts are copied from the packages of a real environment; the source of
# each is named above it.

# tiktoken 0.14.0, dist-info/licenses/LICENSE (the case of audit S6d-002).
MIT_TEXT = """MIT License

Copyright (c) 2022 OpenAI, Shantanu Jain

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

# msgspec 0.23.0, dist-info/licenses/LICENSE (numbered clauses, "COPYRIGHT OWNER")
BSD3_NUMBERED_TEXT = """Copyright (c) 2021, Jim Crist-Harif
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors
  may be used to endorse or promote products derived from this software
  without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""

# starlette 1.10.0, dist-info/licenses/LICENSE.md (bullets, (c) sign, markdown link)
BSD3_BULLETS_TEXT = """Copyright © 2018, [Encode OSS Ltd](https://www.encode.io/).
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of the copyright holder nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""

# mkdocs 1.6.1, dist-info/licenses/LICENSE (no clause numbers)
BSD2_PLAIN_TEXT = """Copyright © 2014-present, Tom Christie. All rights reserved.

Redistribution and use in source and binary forms, with or
without modification, are permitted provided that the following
conditions are met:

Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.
Redistributions in binary form must reproduce the above copyright
notice, this list of conditions and the following disclaimer in
the documentation and/or other materials provided with the
distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND
CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR
CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF
USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED
AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN
ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
"""

# griffelib 2.4.1, dist-info/licenses/LICENSE
ISC_TEXT = """ISC License

Copyright (c) 2021, Timothée Mazzucotelli and contributors

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
"""

# dnspython 2.9.2, dist-info/licenses/LICENSE (an ISC grant and a second, different grant)
ISC_TWO_GRANTS_TEXT = """ISC License

Copyright (C) Dnspython Contributors

Permission to use, copy, modify, and/or distribute this software for
any purpose with or without fee is hereby granted, provided that the
above copyright notice and this permission notice appear in all
copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL
WARRANTIES WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE
AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL
DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR
PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER
TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR
PERFORMANCE OF THIS SOFTWARE.



Copyright (C) 2001-2017 Nominum, Inc.
Copyright (C) Google Inc.

Permission to use, copy, modify, and distribute this software and its
documentation for any purpose with or without fee is hereby granted,
provided that the above copyright notice and this permission notice
appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND NOMINUM DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL NOMINUM BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT
OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
"""

# aiosignal 1.4.0, dist-info/licenses/LICENSE (appendix filled with a real owner)
APACHE_FILLED_TEXT = """Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "{}"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright 2013-2019 Nikolay Kim and Andrew Svetlov

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
"""

# the first 60 lines of dramatiq 2.2.1, dist-info/licenses/COPYING (GPL-3.0)
GPL3_START = """                     GNU GENERAL PUBLIC LICENSE
                       Version 3, 29 June 2007

 Copyright (C) 2007 Free Software Foundation, Inc. <http://fsf.org/>
 Everyone is permitted to copy and distribute verbatim copies
 of this license document, but changing it is not allowed.

                            Preamble

  The GNU General Public License is a free, copyleft license for
software and other kinds of works.

  The licenses for most software and other practical works are designed
to take away your freedom to share and change the works.  By contrast,
the GNU General Public License is intended to guarantee your freedom to
share and change all versions of a program--to make sure it remains free
software for all its users.  We, the Free Software Foundation, use the
GNU General Public License for most of our software; it applies also to
any other work released this way by its authors.  You can apply it to
your programs, too.

  When we speak of free software, we are referring to freedom, not
price.  Our General Public Licenses are designed to make sure that you
have the freedom to distribute copies of free software (and charge for
them if you wish), that you receive source code or can get it if you
want it, that you can change the software or use pieces of it in new
free programs, and that you know you can do these things.

  To protect your rights, we need to prevent others from denying you
these rights or asking you to surrender the rights.  Therefore, you have
certain responsibilities if you distribute copies of the software, or if
you modify it: responsibilities to respect the freedom of others.

  For example, if you distribute copies of such a program, whether
gratis or for a fee, you must pass on to the recipients the same
freedoms that you received.  You must make sure that they, too, receive
or can get the source code.  And you must show them these terms so they
know their rights.

  Developers that use the GNU GPL protect your rights with two steps:
(1) assert copyright on the software, and (2) offer you this License
giving you legal permission to copy, distribute and/or modify it.

  For the developers' and authors' protection, the GPL clearly explains
that there is no warranty for this free software.  For both users' and
authors' sake, the GPL requires that modified versions be marked as
changed, so that their problems will not be attributed erroneously to
authors of previous versions.

  Some devices are designed to deny users access to install or run
modified versions of the software inside them, although the manufacturer
can do so.  This is fundamentally incompatible with the aim of
protecting users' freedom to change the software.  The systematic
pattern of such abuse occurs in the area of products for individuals to
use, which is precisely where it is most unacceptable.  Therefore, we
have designed this version of the GPL to prohibit the practice for those
products.  If such problems arise substantially in other domains, we
stand ready to extend this provision to those domains in future versions
of the GPL, as needed to protect the freedom of users.

"""

AGPL_START = """GNU AFFERO GENERAL PUBLIC LICENSE
Version 3, 19 November 2007

Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>
Everyone is permitted to copy and distribute verbatim copies
of this license document, but changing it is not allowed.
"""

APACHE_PLACEHOLDER_TEXT = APACHE_FILLED_TEXT.replace(
    "Copyright 2013-2019 Nikolay Kim and Andrew Svetlov",
    "Copyright [yyyy] [name of copyright owner]",
).replace('brackets "{}"', 'brackets "[]"')

POLICY_SHA256 = (
    "04d995eba7ddb08c8423a084c956e10dc657321f2ae2f55b032a6762172f79a6"
)
TEXTS_FILE = ROOT / "scripts" / "license-texts.toml"


def ship(root, name, files, **metadata):
    """A package whose dist-info holds the files (path inside the dist-info to
    text or bytes), the way pip writes it."""
    make_dist(root, name, "1.0", **metadata)
    folder = root / f"{name}-1.0.dist-info"
    record_lines = ["METADATA,,"]
    for relative, content in files.items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
        record_lines.append(f"{name}-1.0.dist-info/{relative},,")
    (folder / "RECORD").write_text("\n".join(record_lines) + "\n")


@pytest.fixture(scope="module")
def texts(scan):
    return scan.load_texts(TEXTS_FILE)


def scanned(scan, policy, texts, tmp_path):
    return rows_of(scan, policy, scan.read_dists([tmp_path]), texts=texts)


def verdict(row):
    return (row.license, row.source, row.status)


# -- the data file


def test_the_policy_file_is_the_one_roman_approved():
    """Guard: the known texts live beside the scanner, never in the policy."""
    assert (
        hashlib.sha256(POLICY_FILE.read_bytes()).hexdigest() == POLICY_SHA256
    )


def test_the_known_texts_name_these_licenses(texts):
    assert {known.spdx for known in texts} == {
        "MIT",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "ISC",
        "Apache-2.0",
    }


def test_every_known_text_is_an_allowed_license(policy, texts):
    assert {known.spdx for known in texts} <= set(policy.allow)


def test_every_known_text_has_a_body_after_the_normalisation(scan):
    bodies = tomllib.loads(TEXTS_FILE.read_text("utf-8"))["text"]
    assert bodies
    for entry in bodies:
        assert scan.normal_text(entry["body"], entry["titles"]), entry["spdx"]


def test_every_known_text_lists_its_titles_in_the_data_file():
    for entry in tomllib.loads(TEXTS_FILE.read_text("utf-8"))["text"]:
        assert entry["titles"], entry["spdx"]
        assert all(isinstance(t, str) and t for t in entry["titles"])


def test_a_known_text_without_a_body_is_refused(scan, tmp_path):
    path = tmp_path / "texts.toml"
    path.write_text(
        '[[text]]\nspdx = "MIT"\ntitles = ["MIT License"]\n'
        'body = "MIT License\\n  \\n"\n',
        encoding="utf-8",
    )
    with pytest.raises(scan.LicenseScanError, match=r"MIT.*empty"):
        scan.load_texts(path)


def test_two_licenses_with_the_same_text_are_refused(scan, tmp_path):
    path = tmp_path / "texts.toml"
    path.write_text(
        '[[text]]\nspdx = "MIT"\ntitles = []\nbody = "Same words here."\n'
        '[[text]]\nspdx = "ISC"\ntitles = []\n'
        'body = "  SAME   words\\nhere. "\n',
        encoding="utf-8",
    )
    with pytest.raises(scan.LicenseScanError, match=r"MIT.*ISC|ISC.*MIT"):
        scan.load_texts(path)


def test_a_missing_texts_file_is_refused(scan, tmp_path):
    with pytest.raises(scan.LicenseScanError, match="not found"):
        scan.load_texts(tmp_path / "none.toml")


def test_a_texts_file_that_is_not_toml_is_refused(scan, tmp_path):
    path = tmp_path / "texts.toml"
    path.write_text("this is = not [toml", encoding="utf-8")
    with pytest.raises(scan.LicenseScanError, match="not TOML"):
        scan.load_texts(path)


# -- the normalisation tolerates only what is listed


def test_the_normalisation_drops_case_wrapping_copyright_and_markers(scan):
    plain = scan.normal_text("Redistributions of source code must retain it.")
    noisy = (
        "## BSD License\n\nCopyright (c) 2020 Someone, "
        "[Org](https://example.org)\nAll rights reserved.\n\n"
        "1. REDISTRIBUTIONS of source\n   code must retain\n* it.\n"
    )
    assert scan.normal_text(noisy, ["BSD License"]) == plain


def test_the_normalisation_keeps_every_other_word(scan):
    assert scan.normal_text("Use it.") != scan.normal_text("Use it, mostly.")
    assert scan.normal_text(
        "The code is licensed under the terms below.\nUse it."
    ) != (scan.normal_text("Use it."))


# -- a license that a real package ships


def test_tiktoken_ships_the_mit_text(scan, policy, texts, tmp_path):
    """tiktoken 0.14.0: LICENSE in dist-info/licenses (the case of S6d-002)."""
    ship(
        tmp_path,
        "tikdemo",
        {"licenses/LICENSE": MIT_TEXT},
        License_File="LICENSE",
    )
    row = scanned(scan, policy, texts, tmp_path)["tikdemo"]
    assert verdict(row) == ("MIT", "license-file", "ok")


def test_msgspec_ships_numbered_bsd_3_clause(scan, policy, texts, tmp_path):
    ship(tmp_path, "msgdemo", {"licenses/LICENSE": BSD3_NUMBERED_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["msgdemo"]
    assert verdict(row) == ("BSD-3-Clause", "license-file", "ok")


def test_starlette_ships_bulleted_bsd_3_clause_in_markdown(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "stardemo", {"licenses/LICENSE.md": BSD3_BULLETS_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["stardemo"]
    assert verdict(row) == ("BSD-3-Clause", "license-file", "ok")


def test_mkdocs_ships_bsd_2_clause_without_numbers(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "mkdemo", {"licenses/LICENSE": BSD2_PLAIN_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["mkdemo"]
    assert verdict(row) == ("BSD-2-Clause", "license-file", "ok")


def test_griffelib_ships_isc(scan, policy, texts, tmp_path):
    ship(tmp_path, "grdemo", {"COPYING": ISC_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["grdemo"]
    assert verdict(row) == ("ISC", "license-file", "ok")


def test_aiosignal_ships_apache_with_a_filled_appendix(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "aiodemo", {"licenses/LICENSE": APACHE_FILLED_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["aiodemo"]
    assert verdict(row) == ("Apache-2.0", "license-file", "ok")


def test_apache_with_the_placeholder_appendix_is_found(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "bcdemo", {"licenses/LICENSE": APACHE_PLACEHOLDER_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["bcdemo"]
    assert verdict(row) == ("Apache-2.0", "license-file", "ok")


def test_a_rewrapped_upper_case_text_is_found(scan, policy, texts, tmp_path):
    head = "MIT License\n\nCopyright (c) 2022 OpenAI, Shantanu Jain\n\n"
    body = MIT_TEXT.split("Shantanu Jain\n\n", 1)[1]
    narrow = textwrap.fill(" ".join(body.upper().split()), width=40)
    ship(tmp_path, "wrapped", {"licenses/LICENSE": head + narrow})
    row = scanned(scan, policy, texts, tmp_path)["wrapped"]
    assert verdict(row) == ("MIT", "license-file", "ok")


def test_a_whole_text_in_the_license_field_names_the_license(
    scan, policy, texts, tmp_path
):
    folded = MIT_TEXT.rstrip().replace("\n", "\n        ")
    ship(tmp_path, "fielddemo", {}, License=folded)
    row = scanned(scan, policy, texts, tmp_path)["fielddemo"]
    assert verdict(row) == ("MIT", "license-text", "ok")


# -- what stays UNKNOWN, with a reason that names the file


def test_a_text_with_one_word_changed_stays_unknown(
    scan, policy, texts, tmp_path
):
    changed = MIT_TEXT.replace("WITHOUT WARRANTY", "WITH WARRANTY")
    ship(tmp_path, "forked", {"licenses/LICENSE": changed})
    row = scanned(scan, policy, texts, tmp_path)["forked"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "licenses/LICENSE" in row.reason
    assert "not one of the known license texts" in row.reason


def test_a_known_text_with_an_extra_clause_stays_unknown(
    scan, policy, texts, tmp_path
):
    extra = MIT_TEXT + "\nYou may not use the Software for military work.\n"
    ship(tmp_path, "clause", {"licenses/LICENSE": extra})
    row = scanned(scan, policy, texts, tmp_path)["clause"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "licenses/LICENSE" in row.reason
    assert "extra text" in row.reason


def test_a_known_text_after_an_extra_paragraph_stays_unknown(
    scan, policy, texts, tmp_path
):
    """The shape of librt: a note on top of the real BSD text."""
    note = "The runtime library is licensed under the terms below.\n\n"
    ship(tmp_path, "preamble", {"licenses/LICENSE": note + BSD2_PLAIN_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["preamble"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "extra text" in row.reason


def test_a_known_text_mixed_with_agpl_words_stays_unknown(
    scan, policy, texts, tmp_path
):
    mixed = (
        MIT_TEXT + "\nParts are under the GNU Affero General Public License.\n"
    )
    ship(tmp_path, "mixture", {"licenses/LICENSE": mixed})
    row = scanned(scan, policy, texts, tmp_path)["mixture"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")


def test_the_start_of_the_gpl_text_stays_unknown(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "gpldemo", {"licenses/COPYING": GPL3_START})
    row = scanned(scan, policy, texts, tmp_path)["gpldemo"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "licenses/COPYING" in row.reason


def test_dnspython_with_two_different_grants_stays_unknown(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "dnsdemo", {"licenses/LICENSE": ISC_TWO_GRANTS_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["dnsdemo"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "licenses/LICENSE" in row.reason


def test_an_unknown_text_stays_unknown_and_names_its_file(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "strange", {"LICENSE.txt": "Do what you like, mostly.\n"})
    row = scanned(scan, policy, texts, tmp_path)["strange"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "LICENSE.txt" in row.reason


def test_an_agpl_text_is_never_read_as_a_license(
    scan, policy, texts, tmp_path
):
    """Guard: the same result before the change (AGPL is never a known text)."""
    ship(tmp_path, "affero", {"licenses/LICENSE": AGPL_START})
    row = scanned(scan, policy, texts, tmp_path)["affero"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")


def test_a_short_sentence_in_the_license_field_stays_unknown(
    scan, policy, texts, tmp_path
):
    ship(
        tmp_path,
        "sentence",
        {},
        License="Permission is hereby granted, free of charge",
    )
    row = scanned(scan, policy, texts, tmp_path)["sentence"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")


def test_an_empty_license_file_stays_unknown(scan, policy, texts, tmp_path):
    ship(tmp_path, "blank", {"licenses/LICENSE": "  \n\n \t\n"})
    row = scanned(scan, policy, texts, tmp_path)["blank"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "licenses/LICENSE" in row.reason
    assert "empty" in row.reason


def test_a_file_that_is_not_utf8_stays_unknown_without_a_crash(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "binary", {"licenses/LICENSE": b"\xff\xfe\x00MIT\x80\x81"})
    row = scanned(scan, policy, texts, tmp_path)["binary"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "licenses/LICENSE" in row.reason
    assert "UTF-8" in row.reason


def test_a_known_text_followed_by_a_huge_file_is_never_cut_to_match(
    scan, policy, texts, tmp_path
):
    huge = MIT_TEXT + "\n" + "junk line of nothing\n" * 20_000
    ship(tmp_path, "heavy", {"licenses/LICENSE": huge})
    row = scanned(scan, policy, texts, tmp_path)["heavy"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "licenses/LICENSE" in row.reason
    assert "larger than" in row.reason


def test_files_that_name_different_licenses_stay_unknown(
    scan, policy, texts, tmp_path
):
    ship(
        tmp_path,
        "twofold",
        {"licenses/LICENSE": MIT_TEXT, "licenses/LICENSE.isc": ISC_TEXT},
    )
    row = scanned(scan, policy, texts, tmp_path)["twofold"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "different licenses" in row.reason
    assert "licenses/LICENSE is MIT" in row.reason
    assert "licenses/LICENSE.isc is ISC" in row.reason


def test_a_known_text_beside_an_unknown_file_stays_unknown(
    scan, policy, texts, tmp_path
):
    ship(
        tmp_path,
        "mixed",
        {"licenses/LICENSE": MIT_TEXT, "licenses/COPYING.extra": "custom\n"},
    )
    row = scanned(scan, policy, texts, tmp_path)["mixed"]
    assert row.status == "fail"
    assert "licenses/COPYING.extra" in row.reason


def test_only_a_listed_title_line_is_dropped(scan):
    plain = scan.normal_text("Use it.")
    titles = ["MIT License", "The MIT License"]
    assert scan.normal_text("MIT License\nUse it.", titles) == plain
    assert scan.normal_text("## the  mit license \nUse it.", titles) == plain
    assert scan.normal_text("MIT License\nUse it.") != plain
    assert scan.normal_text("MIT License for all\nUse it.", titles) != plain


def test_a_license_field_is_read_as_text_from_101_characters_or_a_newline(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "oneline", {}, License="x" * 100)
    ship(tmp_path, "longer", {}, License="x" * 101)
    ship(tmp_path, "newline", {}, License="Some words\n  more words")
    rows = scanned(scan, policy, texts, tmp_path)
    assert rows["oneline"].reason == "no license in the metadata"
    assert "METADATA" in rows["longer"].reason
    assert "METADATA" in rows["newline"].reason


def test_a_file_of_exactly_the_limit_is_read_and_a_byte_more_is_not(
    scan, policy, texts, tmp_path
):
    at_limit = "word " * 20_000
    ship(tmp_path, "edge", {"licenses/LICENSE": at_limit})
    ship(tmp_path, "over", {"licenses/LICENSE": at_limit + "x"})
    rows = scanned(scan, policy, texts, tmp_path)
    assert "larger than" not in rows["edge"].reason
    assert "not one of the known license texts" in rows["edge"].reason
    assert "larger than" in rows["over"].reason


def test_a_license_field_of_exactly_the_limit_is_read_and_a_byte_more_is_not(
    scan, policy, texts, tmp_path
):
    at_limit = "word\n" * 20_000
    ship(
        tmp_path,
        "edge",
        {},
        License=at_limit[:100_000].replace("\n", " ") + "\n",
    )
    ship(tmp_path, "over", {}, License="a" * 100_001 + "\n")
    rows = scanned(scan, policy, texts, tmp_path)
    assert "larger than" not in rows["edge"].reason
    assert "larger than" in rows["over"].reason


# -- a license line that only looks like a title or a copyright line


def with_head(head, body=None):
    """The MIT text of tiktoken with its first two lines (title and
    copyright) replaced by `head`."""
    rest = (body or MIT_TEXT).split("Shantanu Jain\n\n", 1)[1]
    return head + rest


def test_a_first_line_that_only_mentions_a_license_is_not_a_title(
    scan, policy, texts, tmp_path
):
    heads = {
        "personal": "Licence: personal use only\n\n",
        "noncom": "Licensed non-commercially only\n\n",
        "military": "No licence for military use\n\n",
    }
    for name, head in heads.items():
        ship(tmp_path, name, {"licenses/LICENSE": with_head(head)})
    rows = scanned(scan, policy, texts, tmp_path)
    for name in heads:
        assert (rows[name].license, rows[name].status) == (
            "UNKNOWN",
            "fail",
        ), name
        assert "licenses/LICENSE" in rows[name].reason, name


def test_the_real_titles_of_the_licenses_are_dropped(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "plain", {"licenses/LICENSE": MIT_TEXT})
    ship(
        tmp_path,
        "the",
        {
            "licenses/LICENSE": with_head(
                "The MIT License\n\nCopyright 2020 A\n\n"
            )
        },
    )
    ship(
        tmp_path,
        "notitle",
        {"licenses/LICENSE": with_head("Copyright (c) 2020 A\n\n")},
    )
    ship(tmp_path, "apache", {"licenses/LICENSE": APACHE_FILLED_TEXT})
    rows = scanned(scan, policy, texts, tmp_path)
    for name in ("plain", "the", "notitle"):
        assert rows[name].license == "MIT", name
    assert rows["apache"].license == "Apache-2.0"


def test_a_sentence_after_copyright_or_a_bare_c_is_not_a_copyright_line(
    scan, policy, texts, tmp_path
):
    heads = {
        "appended": MIT_TEXT
        + "\n(c) Use is restricted to non-commercial purposes.\n",
        "inserted": with_head(
            "MIT License\n\n(c) Use is restricted to non-commercial purposes.\n\n"
        ),
        "prohibit": with_head(
            "MIT License\n\nCopyright (c) 2020 Foo. Commercial use is prohibited.\n\n"
        ),
        "semicolon": with_head(
            "MIT License\n\nCopyright 2020 X; you may not redistribute.\n\n"
        ),
        "lower": with_head(
            "MIT License\n\nCopyright (c) 2020 Acme you may not redistribute\n\n"
        ),
        "long": with_head(
            "MIT License\n\nCopyright (c) 2020 " + "Foo " * 40 + "\n\n"
        ),
        "reserved": with_head(
            "MIT License\n\nCopyright (c) 2020 Foo\nAll rights reserved except one.\n\n"
        ),
    }
    for name, text in heads.items():
        ship(tmp_path, name, {"licenses/LICENSE": text})
    rows = scanned(scan, policy, texts, tmp_path)
    for name in heads:
        assert (rows[name].license, rows[name].status) == (
            "UNKNOWN",
            "fail",
        ), name


def test_a_tampered_first_line_of_apache_section_four_c_stays_unknown(
    scan, policy, texts, tmp_path
):
    line = "(c) You must retain, in the Source form of any Derivative Works"
    assert line in APACHE_FILLED_TEXT
    tampered = APACHE_FILLED_TEXT.replace(
        line, "(c) You need not retain anything"
    )
    ship(tmp_path, "tamper", {"licenses/LICENSE": tampered})
    row = scanned(scan, policy, texts, tmp_path)["tamper"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")


def test_copyright_lines_with_several_holders_are_dropped(
    scan, policy, texts, tmp_path
):
    heads = {
        "holders": "Copyright (c) 2001-2017 Nominum, Inc. and Google LLC, 2020 Jo Smith Jr.\n\n",
        "markdown": "Copyright \u00a9 2018, [Encode OSS Ltd](https://www.encode.io/).\nAll rights reserved.\n\n",
        "present": "Copyright \u00a9 2014-present, Tom Christie. All rights reserved.\n\n",
        "contrib": "Copyright (c) 2021, Timothee M and contributors\n\n",
        "holder": "Copyright (C) Dnspython Contributors\n\n",
        "placeholder": "Copyright (c) <year> <copyright holders>\n\n",
    }
    for name, head in heads.items():
        ship(
            tmp_path,
            name,
            {"licenses/LICENSE": with_head("MIT License\n\n" + head)},
        )
    rows = scanned(scan, policy, texts, tmp_path)
    for name in heads:
        assert rows[name].license == "MIT", name


COPYRIGHT_EXPLOITS: tuple[str, ...] = (
    "Copyright (c) 2020 Foo Commercial Use Prohibited",
    "Copyright (c) 2020 The Use Of This Software Is Prohibited",
    "Copyright (c) 2020 Foo Redistribution Is Forbidden Without Payment",
    "Copyright (c) 2020 Foo Is Required To Approve Every Use",
    "Copyright (c) 2020 Foo and The Software May Not Be Used By Governments",
    "Copyright (c) 2020 Foo AND ANY USE IS PROHIBITED",
    "Copyright (c) 2020 ALL USE PROHIBITED",
    "Copyright (c) 2020 No Use",
    "Copyright (c) 2020 Foo Not For Military Use",
    "Copyright (c) 2020 Foo Non-Commercial Use Only",
    "Copyright (c) 2020 Foo GPL Licensed Only",
    "Copyright (c) 2020 Foo, Licensed Only To Non-Profits",
    "Copyright (c) 2020 Foo Inc. Commercial Use Prohibited",
    "Copyright (c) 2020 Foo Ltd Redistribution Forbidden",
    "Copyright (c) 2020 Foo Co. No Warranty Is Given Or Implied By Anyone",
    "Copyright (c) 2020 Foo & Commercial Use Prohibited",
    "Copyright (c) 2020 Foo/Commercial/Use/Prohibited",
    "Copyright (c) 2020 Foo's Commercial Use Prohibited",
    "Copyright (c) 2020 Foo Banned Everywhere",
    "Copyright (c) 2020 " + " ".join(["Alpha"] * 13),
    "Copyright \u00a9 2020 Foo Commercial Use Prohibited",
    "Copyright Foo Commercial Use Prohibited",
    "Copyright (c) 2020 <Commercial use prohibited unless you pay>",
    "Copyright (c) 2020 {Commercial Use Prohibited}",
    "Copyright (c) 2020 <a>Commercial</a> Use Prohibited",
    "Copyright (c) 2020 [Commercial Use Prohibited](x)",
    "Copyright (c) 2020 [Foo](http://x/commercial-use-is-prohibited-without-license)",
    "Copyright (c) 2020 [Foo](ftp://example.org/x)",
    "Copyright (c) 2020 [Foo](http://example.org/a b)",
    "Copyright (c) 2020 [Foo](http://example.org/" + "a" * 80 + ")",
    "Copyright (c) 2020 Fo\u200bo Commercial",
    "Copyright (c) 2020 Fo\u200bo",
    "Copyright (c) 2020 Foo\tCommercial\tUse\tProhibited",
)


# Round 3: the same restrictions written so that a plain word list misses them.
HOLDER_PROBES = (
    # camel case and words run together
    "NoCommercialUse",
    "CommercialUseProhibited",
    "NonCommercial",
    "Noncommercial",
    "NOCOMMERCIAL",
    "EvaluationOnly",
    "[Foo](https://x.y/NoCommercialUse)",
    "<nocommercialuse@x>",
    # look-alike letters, accents and digits for letters
    "Commerci\u0430l Use",
    "\u0420rohibited",
    "\uff30rohibited",
    "\uff23ommercialUseProhibited",
    "Prohibit\u00e9d",
    "Commercia1",
    "C0mmercial Us3 Pr0hibited",
    # other forms of the same words
    "Prohibits",
    "Prohibition",
    "Prohibit",
    "Forbids",
    "Commercially",
    "Commerce",
    "Permitted",
    "Permits",
    "Permit",
    "Permissions",
    "Uses",
    "Using",
    "Users",
    "Licenses",
    "Licensing",
    "Licensor",
    "Ban",
    "Cannot",
    "Cant",
    "Wont",
    "Mustnt",
    "Should",
    "Isn't",
    "Needs Approval",
    "Unpaid",
    "Nonfree",
    "Paywall",
)
COPYRIGHT_EXPLOITS = COPYRIGHT_EXPLOITS + tuple(
    f"Copyright (c) 2020 Foo {probe}" for probe in HOLDER_PROBES
)


def test_a_restriction_in_the_copyright_line_of_every_known_text_stays_unknown(
    scan, policy, texts, tmp_path
):
    originals = {
        "isc": (
            ISC_TEXT,
            "Copyright (c) 2021, Timoth\u00e9e Mazzucotelli and contributors",
        ),
        "bsd": (BSD3_NUMBERED_TEXT, "Copyright (c) 2021, Jim Crist-Harif"),
        "apache": (
            APACHE_FILLED_TEXT,
            "Copyright 2013-2019 Nikolay Kim and Andrew Svetlov",
        ),
    }
    for kind, (text, line) in originals.items():
        assert line in text, kind
        for index, exploit in enumerate(COPYRIGHT_EXPLOITS):
            ship(
                tmp_path,
                f"{kind}{index}",
                {"licenses/LICENSE": text.replace(line, exploit, 1)},
            )
    rows = scanned(scan, policy, texts, tmp_path)
    for kind in originals:
        for index, exploit in enumerate(COPYRIGHT_EXPLOITS):
            row = rows[f"{kind}{index}"]
            assert (row.license, row.status) == ("UNKNOWN", "fail"), (
                kind,
                exploit,
            )


def test_no_line_that_carries_a_restriction_is_a_copyright_line(scan):
    for line in COPYRIGHT_EXPLOITS:
        assert scan.is_copyright_line(line) is False, line


def test_a_restriction_in_the_place_of_the_copyright_line_stays_unknown(
    scan, policy, texts, tmp_path
):
    for index, line in enumerate(COPYRIGHT_EXPLOITS):
        text = with_head("MIT License\n\n" + line + "\n\n")
        ship(tmp_path, f"replaced{index}", {"licenses/LICENSE": text})
    rows = scanned(scan, policy, texts, tmp_path)
    for index, line in enumerate(COPYRIGHT_EXPLOITS):
        row = rows[f"replaced{index}"]
        assert (row.license, row.status) == ("UNKNOWN", "fail"), line


def test_a_restriction_added_to_a_genuine_text_stays_unknown(
    scan, policy, texts, tmp_path
):
    for index, line in enumerate(COPYRIGHT_EXPLOITS):
        text = MIT_TEXT.replace("\n\nThe above", f"\n\n{line}\n\nThe above")
        ship(tmp_path, f"added{index}", {"licenses/LICENSE": text})
        ship(
            tmp_path,
            f"tail{index}",
            {"licenses/LICENSE": MIT_TEXT + "\n" + line + "\n"},
        )
    rows = scanned(scan, policy, texts, tmp_path)
    for index, line in enumerate(COPYRIGHT_EXPLOITS):
        for kind in ("added", "tail"):
            row = rows[f"{kind}{index}"]
            assert (row.license, row.status) == ("UNKNOWN", "fail"), line


def test_a_line_that_is_not_a_copyright_line_is_false_not_none(scan):
    assert scan.is_copyright_line("Use it.") is False
    assert scan.is_copyright_line("Copyright (c) 2020 Foo; bar") is False
    assert scan.is_copyright_line("Copyright (c) 2020 " + "A" * 102) is False
    assert scan.is_copyright_line("Copyright (c) 2020 Foo, Bar") is True


def test_a_link_url_of_80_characters_is_read_and_one_of_81_is_not(scan):
    url = "http://example.org/"
    exact = url + "a" * (80 - len(url))
    assert scan.is_copyright_line(f"Copyright (c) 2020 [Foo]({exact})") is True
    assert (
        scan.is_copyright_line(f"Copyright (c) 2020 [Foo]({exact}a)") is False
    )


def test_a_word_that_mixes_letters_and_digits_is_not_a_name(scan):
    assert scan.is_copyright_line("Copyright (c) 2019-2022 Burnett01") is False
    assert scan.is_copyright_line("Copyright (c) 2020 Foo3 Bar") is False
    assert scan.is_copyright_line("Copyright (c) 2019-2022 Burnett") is True


def test_real_holder_lines_stay_copyright_lines(scan):
    for line in (
        "Copyright (c) 2022 OpenAI, Shantanu Jain",
        "Copyright (c) 2001-2017 Nominum, Inc. and Google LLC, 2020 Jo Smith Jr.",
        "Copyright \u00a9 2018, [Encode OSS Ltd](https://www.encode.io/).",
        "Copyright \u00a9 2014-present, Tom Christie. All rights reserved.",
        "Copyright (c) 2021, Timothee M and contributors",
        "Copyright (C) Dnspython Contributors",
        "Copyright (c) <year> <copyright holders>",
        "Copyright [yyyy] [name of copyright owner]",
        "Copyright {yyyy} {name of copyright owner}",
        "Copyright (c) 2019 ActiveState Software Inc.",
        "Copyright (c) 2021, Timoth\u00e9e Mazzucotelli and contributors",
        "Copyright (c) 2021 Jos\u00e9 \u0141ukasz van Berg",
        "Copyright (c) 2024 NVIDIA CORPORATION & AFFILIATES",
    ):
        assert scan.is_copyright_line(line) is True, line


def test_a_copyright_line_is_dropped_up_to_120_characters_and_not_beyond(scan):
    head = "Copyright (c) 2020 "
    assert scan.normal_text(head + "A" * 101 + "\nUse it.") == "use it."
    assert scan.normal_text(head + "A" * 102 + "\nUse it.") != "use it."


def test_the_known_texts_cannot_be_changed_after_loading(texts):
    with pytest.raises(dataclasses.FrozenInstanceError):
        texts[0].spdx = "GPL-3.0-only"


def test_a_license_file_that_cannot_be_read_makes_the_package_unknown(
    scan, policy, texts, tmp_path
):
    """A directory in the place of a file (RECORD lists it): the reason names
    the file instead of saying that there is no license in the metadata."""
    ship(tmp_path, "isdir", {})
    folder = tmp_path / "isdir-1.0.dist-info"
    (folder / "RECORD").write_text(
        "isdir-1.0.dist-info/METADATA,,\nisdir-1.0.dist-info/licenses/LICENSE,,\n"
    )
    (folder / "licenses" / "LICENSE").mkdir(parents=True)
    row = scanned(scan, policy, texts, tmp_path)["isdir"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "licenses/LICENSE could not be read" in row.reason


# -- which files are read


def test_license_files_are_found_by_name_in_any_case_and_extension(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "british", {"LICENCE": MIT_TEXT})
    ship(tmp_path, "lower", {"licenses/license": MIT_TEXT})
    ship(tmp_path, "copying", {"COPYING.txt": MIT_TEXT})
    ship(tmp_path, "dashed", {"licenses/LICENSE-MIT": MIT_TEXT})
    rows = scanned(scan, policy, texts, tmp_path)
    for name in ("british", "lower", "copying", "dashed"):
        assert verdict(rows[name]) == ("MIT", "license-file", "ok"), name


def test_a_license_file_in_a_folder_of_licenses_is_found_up_to_depth_three(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "deep", {"licenses/a/b/LICENSE": MIT_TEXT})
    ship(tmp_path, "toodeep", {"licenses/a/b/c/LICENSE": MIT_TEXT})
    ship(tmp_path, "elsewhere", {"other/LICENSE": MIT_TEXT})
    rows = scanned(scan, policy, texts, tmp_path)
    assert verdict(rows["deep"]) == ("MIT", "license-file", "ok")
    assert rows["toodeep"].license == "UNKNOWN"
    assert rows["elsewhere"].license == "UNKNOWN"


def test_a_file_that_is_not_a_license_file_is_not_read(
    scan, policy, texts, tmp_path
):
    """Guard: the same result before the change."""
    ship(tmp_path, "readme", {"licenses/NOTES": MIT_TEXT})
    row = scanned(scan, policy, texts, tmp_path)["readme"]
    assert row.license == "UNKNOWN"
    assert row.reason == "no license in the metadata"


# -- the file and the metadata together


def test_an_expression_wins_over_a_file_that_says_something_else(
    scan, policy, texts, tmp_path
):
    """Guard: the expression of the metadata is trusted first; a file that
    names another license or holds an unknown text is ignored, as it was."""
    ship(
        tmp_path,
        "declared",
        {"licenses/LICENSE": MIT_TEXT},
        License_Expression="Apache-2.0",
    )
    ship(
        tmp_path,
        "twin",
        {"licenses/LICENSE": "custom words\n"},
        License_Expression="MIT",
    )
    rows = scanned(scan, policy, texts, tmp_path)
    assert verdict(rows["declared"]) == (
        "Apache-2.0",
        "license-expression",
        "ok",
    )
    assert verdict(rows["twin"]) == ("MIT", "license-expression", "ok")


def test_a_short_license_field_wins_over_a_file_that_says_something_else(
    scan, policy, texts, tmp_path
):
    ship(tmp_path, "named", {"licenses/LICENSE": ISC_TEXT}, License="MIT")
    row = scanned(scan, policy, texts, tmp_path)["named"]
    assert verdict(row) == ("MIT", "license-field", "ok")


def test_a_text_in_the_field_and_a_file_that_agree_name_the_license(
    scan, policy, texts, tmp_path
):
    ship(
        tmp_path,
        "agree",
        {"licenses/LICENSE": MIT_TEXT},
        License=MIT_TEXT.rstrip().replace("\n", "\n        "),
    )
    row = scanned(scan, policy, texts, tmp_path)["agree"]
    assert (row.license, row.status) == ("MIT", "ok")


def test_a_text_in_the_field_and_a_file_that_differ_stay_unknown(
    scan, policy, texts, tmp_path
):
    ship(
        tmp_path,
        "differ",
        {"licenses/LICENSE": ISC_TEXT},
        License=MIT_TEXT.rstrip().replace("\n", "\n        "),
    )
    row = scanned(scan, policy, texts, tmp_path)["differ"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")
    assert "different licenses" in row.reason


def test_a_classifier_that_contradicts_the_text_stays_unknown(
    scan, policy, texts, tmp_path
):
    ship(
        tmp_path,
        "liar",
        {"licenses/LICENSE": MIT_TEXT},
        Classifier="License :: OSI Approved :: Apache Software License",
    )
    row = scanned(scan, policy, texts, tmp_path)["liar"]
    assert row.status == "fail"
    assert "contradicts" in row.reason


def test_without_known_texts_a_shipped_text_names_nothing(
    scan, policy, tmp_path
):
    ship(tmp_path, "bare", {"licenses/LICENSE": MIT_TEXT})
    row = rows_of(scan, policy, scan.read_dists([tmp_path]))["bare"]
    assert (row.license, row.status) == ("UNKNOWN", "fail")


def test_the_command_reads_a_shipped_text_with_the_default_texts_file(
    scan, tmp_path, capsys
):
    site = tmp_path / "site"
    site.mkdir()
    ship(site, "tikdemo", {"licenses/LICENSE": MIT_TEXT})
    ship(site, "strange", {"licenses/LICENSE": "Do what you like.\n"})
    code = scan.main(
        [
            "--policy",
            str(POLICY_FILE),
            "--exceptions",
            str(EXCEPTIONS_FILE),
            "--path",
            str(site),
        ],
        today=TODAY,
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "| tikdemo | 1.0 | MIT | license-file | ok |" in out
    assert "strange" in out
    assert "licenses/LICENSE" in out


# --------------------------------------------------------------- the verdict


def test_an_allowed_license_passes_and_a_denied_one_fails(scan, policy):
    rows = rows_of(
        scan,
        policy,
        [
            record(scan, "good", expression="MIT"),
            record(scan, "bad", expression="GPL-3.0-only"),
            record(scan, "maybe", expression="LGPL-3.0-only"),
            record(scan, "odd", expression="Some-Rare-License-1.0"),
            record(scan, "class", expression="MPL-2.0"),
        ],
    )
    assert rows["good"].status == "ok"
    assert rows["bad"].status == "fail"
    assert rows["maybe"].status == "warn"
    assert rows["odd"].status == "warn"
    assert rows["class"].status == "ok"
    assert "deny" in rows["bad"].reason


def test_our_own_packages_are_not_scanned(scan, policy):
    rows = rows_of(
        scan,
        policy,
        [
            record(scan, "beanie", expression="BUSL-1.1"),
            record(scan, "beanie-core", expression="BUSL-1.1"),
            record(scan, "other", expression="MIT"),
        ],
    )
    assert set(rows) == {"other"}


def test_the_tools_profile_warns_where_the_runtime_profile_fails(scan, policy):
    dists = [record(scan, "lint", expression="GPL-3.0-only")]
    assert (
        rows_of(scan, policy, dists, profile="runtime")["lint"].status
        == "fail"
    )
    assert (
        rows_of(scan, policy, dists, profile="tools")["lint"].status == "warn"
    )


def test_the_result_is_sorted_by_the_name(scan, policy):
    names = [
        row.name
        for row in scan.evaluate(
            [
                record(scan, "b", expression="MIT"),
                record(scan, "a", expression="MIT"),
            ],
            policy,
            [],
            "runtime",
            TODAY,
        )
    ]
    assert names == ["a", "b"]


# ---------------------------------------------------------------- exceptions


def test_a_signed_exception_lets_a_package_through(scan, policy, tmp_path):
    found = exceptions_from(scan, tmp_path, exception_text())
    rows = rows_of(
        scan, policy, [record(scan, expression="LGPL-3.0-only")], found
    )
    assert rows["pkg"].status == "exception"
    assert "dynamic import" in rows["pkg"].reason


def test_an_exception_is_for_one_license_and_a_range_of_versions(
    scan, policy, tmp_path
):
    found = exceptions_from(scan, tmp_path, exception_text())
    changed = rows_of(
        scan, policy, [record(scan, expression="GPL-3.0-only")], found
    )
    assert changed["pkg"].status == "fail"
    newer = rows_of(
        scan,
        policy,
        [record(scan, version="2.0", expression="LGPL-3.0-only")],
        found,
    )
    assert newer["pkg"].status == "warn"


def test_an_exception_for_a_name_in_another_spelling_matches(
    scan, policy, tmp_path
):
    found = exceptions_from(scan, tmp_path, exception_text(package="My_Pkg"))
    rows = rows_of(
        scan,
        policy,
        [record(scan, "my-pkg", expression="LGPL-3.0-only")],
        found,
    )
    assert rows["my-pkg"].status == "exception"


def test_an_exception_can_cover_a_denied_license(scan, policy, tmp_path):
    found = exceptions_from(
        scan,
        tmp_path,
        exception_text(spdx="GPL-3.0-only", where="a utility of the docs"),
    )
    rows = rows_of(
        scan, policy, [record(scan, expression="GPL-3.0-only")], found
    )
    assert rows["pkg"].status == "exception"


@pytest.mark.parametrize("spdx", ["AGPL-3.0-only", "SSPL-1.0"])
def test_agpl_and_sspl_are_never_excepted(scan, policy, tmp_path, spdx):
    found = exceptions_from(scan, tmp_path, exception_text(spdx=spdx))
    rows = rows_of(scan, policy, [record(scan, expression=spdx)], found)
    assert rows["pkg"].status == "fail"
    assert "never" in rows["pkg"].reason


@pytest.mark.parametrize(
    "spdx",
    [
        "MIT AND AGPL-3.0-only",
        "(AGPL-3.0-only)",
        "MIT AND SSPL-1.0",
        "GPL-3.0-only AND AGPL-3.0-only",
        "MIT AND AGPL-3.0-only WITH Classpath-exception-2.0",
        "AGPL-3.0-only )",  # not an expression: the whole text is checked
    ],
)
def test_agpl_and_sspl_in_an_expression_are_never_excepted(
    scan, policy, tmp_path, spdx
):
    found = exceptions_from(scan, tmp_path, exception_text(spdx=spdx))
    rows = rows_of(scan, policy, [record(scan, expression=spdx)], found)
    assert rows["pkg"].status == "fail"
    assert "never" in rows["pkg"].reason


def test_an_exception_past_its_review_date_fails(scan, policy, tmp_path):
    found = exceptions_from(
        scan, tmp_path, exception_text(review_by="2026-12-01")
    )
    rows = rows_of(
        scan, policy, [record(scan, expression="LGPL-3.0-only")], found
    )
    assert rows["pkg"].status == "fail"
    assert "review" in rows["pkg"].reason


def test_an_exception_for_an_unknown_license_needs_the_word_unknown(
    scan, policy, tmp_path
):
    found = exceptions_from(scan, tmp_path, exception_text(spdx="UNKNOWN"))
    rows = rows_of(scan, policy, [record(scan)], found)
    assert rows["pkg"].status == "exception"


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"approved_by": "A2"}, "approved_by"),
        ({"approved_by": ""}, "approved_by"),
        ({"reason": ""}, "reason"),
        ({"date": "yesterday"}, "date"),
        ({"review_by": "soon"}, "review_by"),
        ({"versions": "newest"}, "versions"),
    ],
)
def test_an_exception_with_a_bad_field_is_refused(
    scan, policy, tmp_path, changes, message
):
    with pytest.raises(scan.LicenseScanError, match=message):
        exceptions_from(scan, tmp_path, exception_text(**changes))


def test_an_exception_missing_a_field_is_refused(scan, policy, tmp_path):
    text = exception_text().replace(
        'reason = "dynamic import, not shipped"\n', ""
    )
    with pytest.raises(scan.LicenseScanError, match="reason"):
        exceptions_from(scan, tmp_path, text)


def test_an_exception_with_an_unknown_field_is_refused(scan, policy, tmp_path):
    with pytest.raises(scan.LicenseScanError, match="colour"):
        exceptions_from(scan, tmp_path, exception_text(colour="red"))


def test_a_file_that_is_not_toml_is_refused(scan, policy, tmp_path):
    with pytest.raises(scan.LicenseScanError, match="TOML"):
        exceptions_from(scan, tmp_path, "this is not = = toml")


def test_a_missing_exceptions_file_is_refused(scan, policy, tmp_path):
    with pytest.raises(scan.LicenseScanError, match="not found"):
        scan.load_exceptions(tmp_path / "nothing.toml", policy=policy)


# ------------------------------------------------------- the previous report


def test_a_license_that_changed_since_the_previous_build_fails(scan, policy):
    previous = {"pkg": "MIT", "same": "MIT"}
    rows = scan.evaluate(
        [
            record(scan, "pkg", version="2.0", expression="Apache-2.0"),
            record(scan, "same", expression="MIT"),
            record(scan, "new", expression="MIT"),
        ],
        policy,
        [],
        "runtime",
        TODAY,
        previous=previous,
    )
    by_name = {row.name: row for row in rows}
    assert by_name["pkg"].status == "fail"
    assert "changed" in by_name["pkg"].reason
    assert by_name["same"].status == "ok"
    assert by_name["new"].status == "ok"


def test_the_previous_report_is_read_from_the_json_of_a_run(scan, tmp_path):
    report = tmp_path / "before.json"
    report.write_text(
        json.dumps({"packages": [{"name": "Pkg_One", "license": "MIT"}]}),
        encoding="utf-8",
    )
    assert scan.load_previous(report) == {"pkg-one": "MIT"}


# --------------------------------------------------------- reading the world


def test_the_installed_distributions_are_read_from_a_folder(scan, tmp_path):
    make_dist(tmp_path, "alpha", "1.0", License_Expression="MIT")
    make_dist(
        tmp_path,
        "beta",
        "2.1",
        License="MIT License",
        Classifier="License :: OSI Approved :: MIT License",
    )
    found = {d.name: d for d in scan.read_dists([tmp_path])}
    assert found["alpha"].expression == "MIT"
    assert found["alpha"].version == "1.0"
    assert found["beta"].license_field == "MIT License"
    assert found["beta"].classifiers == (
        "License :: OSI Approved :: MIT License",
    )


def test_an_environment_is_read_through_its_interpreter(scan):
    found = {d.name.lower(): d for d in scan.read_env(sys.executable)}
    assert "pytest" in found
    assert found["pytest"].version
    assert found["pytest"].expression or found["pytest"].license_field


def test_an_interpreter_that_does_not_exist_is_refused(scan):
    with pytest.raises(scan.LicenseScanError, match="interpreter"):
        scan.read_env("/no/such/python")


# ---------------------------------------------------------------- the report


def test_the_report_is_a_table_and_a_json_file(scan, policy, tmp_path):
    rows = scan.evaluate(
        [
            record(scan, "good", version="1.2", expression="MIT"),
            record(scan, "bad", version="3.0", expression="GPL-3.0-only"),
        ],
        policy,
        [],
        "runtime",
        TODAY,
    )
    table = scan.render_markdown(rows, "runtime")
    assert "| package | version | license | source | status | note |" in table
    assert "| good | 1.2 | MIT | license-expression | ok |" in table
    assert "| bad | 3.0 | GPL-3.0-only | license-expression | fail |" in table
    data = json.loads(scan.render_json(rows, "runtime"))
    assert data["profile"] == "runtime"
    assert {p["name"] for p in data["packages"]} == {"good", "bad"}
    assert data["packages"][0]["license"] in {"MIT", "GPL-3.0-only"}


# ----------------------------------------------------------------- the command


def run_main(scan, tmp_path, *args):
    return scan.main(
        [
            "--policy",
            str(POLICY_FILE),
            "--exceptions",
            str(EXCEPTIONS_FILE),
            *args,
        ],
        today=TODAY,
    )


def test_the_command_fails_for_a_denied_license_and_writes_the_report(
    scan, tmp_path, capsys
):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "good", "1.0", License_Expression="MIT")
    make_dist(site, "bad", "1.0", License_Expression="GPL-3.0-only")
    markdown = tmp_path / "licenses.md"
    report = tmp_path / "licenses.json"
    code = run_main(
        scan,
        tmp_path,
        "--path",
        str(site),
        "--report-md",
        str(markdown),
        "--report-json",
        str(report),
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "bad" in out
    assert "fail" in out
    assert "| bad | 1.0 | GPL-3.0-only |" in markdown.read_text(
        encoding="utf-8"
    )
    assert len(json.loads(report.read_text(encoding="utf-8"))["packages"]) == 2


def test_the_command_passes_on_allowed_licenses_and_warns_on_a_decision(
    scan, tmp_path, capsys
):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "good", "1.0", License_Expression="MIT")
    make_dist(site, "maybe", "1.0", License_Expression="LGPL-3.0-only")
    assert run_main(scan, tmp_path, "--path", str(site)) == 0
    out = capsys.readouterr().out
    assert "warn" in out
    assert "needs a decision" in out


def test_the_command_fails_for_unknown(scan, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "nameless", "1.0")
    assert run_main(scan, tmp_path, "--path", str(site)) == 1


def test_the_command_takes_the_tools_profile(scan, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "lint", "1.0", License_Expression="GPL-3.0-only")
    assert run_main(scan, tmp_path, "--path", str(site)) == 1
    assert (
        run_main(scan, tmp_path, "--path", str(site), "--profile", "tools")
        == 0
    )


def test_the_command_fails_for_a_changed_license(scan, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "pkg", "2.0", License_Expression="Apache-2.0")
    before = tmp_path / "before.json"
    before.write_text(
        json.dumps({"packages": [{"name": "pkg", "license": "MIT"}]}),
        encoding="utf-8",
    )
    assert run_main(scan, tmp_path, "--path", str(site)) == 0
    assert (
        run_main(
            scan, tmp_path, "--path", str(site), "--previous", str(before)
        )
        == 1
    )


def test_the_command_uses_an_exception_of_the_file(scan, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "pkg", "1.5", License_Expression="LGPL-3.0-only")
    exceptions = tmp_path / "exceptions.toml"
    exceptions.write_text(exception_text(), encoding="utf-8")
    code = scan.main(
        [
            "--policy",
            str(POLICY_FILE),
            "--exceptions",
            str(exceptions),
            "--path",
            str(site),
        ],
        today=TODAY,
    )
    assert code == 0


def test_the_command_stops_on_a_broken_exceptions_file(scan, tmp_path, capsys):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "pkg", "1.0", License_Expression="MIT")
    exceptions = tmp_path / "exceptions.toml"
    exceptions.write_text(exception_text(approved_by="A2"), encoding="utf-8")
    code = scan.main(
        [
            "--policy",
            str(POLICY_FILE),
            "--exceptions",
            str(exceptions),
            "--path",
            str(site),
        ],
        today=TODAY,
    )
    assert code == 2
    assert "approved_by" in capsys.readouterr().err


def test_the_command_runs_as_a_script_on_an_environment():
    run = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--python",
            sys.executable,
            "--profile",
            "tools",
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert run.returncode in (0, 1), run.stderr
    assert "| package | version | license |" in run.stdout


# ------------------------------------------------------- the edges of the code


@pytest.mark.parametrize(
    "expression",
    ["MIT OR", "(MIT", ")", "MIT WITH", "OR MIT", "MIT $ GPL", "MIT AND"],
)
def test_a_broken_expression_is_unknown(scan, policy, expression):
    assert scan.classify(expression, policy, "runtime") == "unknown"


def test_a_field_with_a_slash_is_not_read_as_a_license(scan, policy):
    found = scan.license_of(record(scan, field="MIT/X11 style"), policy)
    assert found == (None, "none")


def test_a_policy_that_is_missing_or_broken_is_refused(scan, tmp_path):
    with pytest.raises(scan.LicenseScanError, match="not found"):
        scan.load_policy(tmp_path / "nothing.toml")
    broken = tmp_path / "policy.toml"
    broken.write_text("not = = toml", encoding="utf-8")
    with pytest.raises(scan.LicenseScanError, match="TOML"):
        scan.load_policy(broken)
    text = POLICY_FILE.read_text(encoding="utf-8")
    cut = tmp_path / "cut.toml"
    cut.write_text(text.replace("[review]", "[other]"), encoding="utf-8")
    with pytest.raises(scan.LicenseScanError, match=r"\[review\]"):
        scan.load_policy(cut)
    wrong = tmp_path / "wrong.toml"
    wrong.write_text(
        text.replace(
            'approvers = ["Lawyer", "Roman"]', 'approvers = "Lawyer"'
        ),
        encoding="utf-8",
    )
    with pytest.raises(scan.LicenseScanError, match="approvers"):
        scan.load_policy(wrong)


def test_an_exceptions_file_with_an_unknown_table_is_refused(
    scan, policy, tmp_path
):
    with pytest.raises(scan.LicenseScanError, match="table"):
        exceptions_from(scan, tmp_path, "[something]\nx = 1\n")


def test_a_version_that_is_not_a_version_matches_no_exception(
    scan, policy, tmp_path
):
    found = exceptions_from(scan, tmp_path, exception_text())
    rows = rows_of(
        scan,
        policy,
        [record(scan, version="not-a-version", expression="LGPL-3.0-only")],
        found,
    )
    assert rows["pkg"].status == "warn"


def test_the_first_copy_of_a_package_counts_and_a_nameless_one_is_skipped(
    scan,
    tmp_path,
):
    first = tmp_path / "one"
    second = tmp_path / "two"
    first.mkdir()
    second.mkdir()
    make_dist(first, "dup", "1.0", License_Expression="MIT")
    make_dist(second, "dup", "2.0", License_Expression="GPL-3.0-only")
    nameless = first / "x-0.dist-info"
    nameless.mkdir()
    (nameless / "METADATA").write_text(
        "Metadata-Version: 2.4\nVersion: 0\n", encoding="utf-8"
    )
    found = scan.read_dists([first, second])
    assert [(d.name, d.version) for d in found] == [("dup", "1.0")]


def test_an_interpreter_that_fails_is_refused(scan, monkeypatch, tmp_path):
    # a json module that fails to load: the interpreter exits with an error
    (tmp_path / "json.py").write_text("raise RuntimeError('broken')")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    with pytest.raises(scan.LicenseScanError, match="could not list"):
        scan.read_env(sys.executable)


def test_the_name_of_a_package_matches_in_any_spelling(scan, policy, tmp_path):
    found = exceptions_from(
        scan,
        tmp_path,
        exception_text(package="typing-extensions", spdx="LGPL-3.0-only"),
    )
    rows = rows_of(
        scan,
        policy,
        [record(scan, "Typing_Extensions", expression="LGPL-3.0-only")],
        found,
    )
    assert rows["Typing_Extensions"].status == "exception"


def test_an_exception_works_through_the_day_of_its_review_date(
    scan, policy, tmp_path
):
    found = exceptions_from(
        scan, tmp_path, exception_text(review_by="2026-12-02")
    )
    dists = [record(scan, expression="LGPL-3.0-only")]
    today = scan.evaluate(dists, policy, found, "runtime", TODAY)[0]
    tomorrow = scan.evaluate(
        dists, policy, found, "runtime", TODAY + datetime.timedelta(days=1)
    )[0]
    assert today.status == "exception"
    assert tomorrow.status == "fail"
    assert "review" in tomorrow.reason


def test_a_multi_line_or_long_license_field_is_not_a_name(scan, policy):
    # every word is an allowed identifier, but the field is a text, not a name
    classes = ["License :: OSI Approved :: MIT License"]
    many = record(scan, field="MIT\nMIT", classes=classes)
    assert scan.license_of(many, policy) == ("MIT", "classifier")
    long = record(scan, field="MIT " * 40, classes=classes)
    assert scan.license_of(long, policy) == ("MIT", "classifier")
    short = record(scan, field="MIT", classes=classes)
    assert scan.license_of(short, policy) == ("MIT", "license-field")


def test_a_plus_after_an_identifier_is_read_as_the_same_license(scan, policy):
    assert scan.classify("Elastic-2.0+", policy, "runtime") == "deny"
    assert scan.classify("CC-BY-4.0+", policy, "runtime") == "review"


# ------------------------------------- the changes of question 548 (Roman)

BASELINE_FILE = ROOT / "scripts" / "licenses" / "license-baseline.toml"


def package(root, files):
    """A folder that holds the given files."""
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


MIT_CLASSIFIER = "License :: OSI Approved :: MIT License"
APACHE_CLASSIFIER = "License :: OSI Approved :: Apache Software License"


@pytest.mark.parametrize(
    "classifier, guess",
    [
        ("License :: OSI Approved :: MIT License", "MIT"),
        ("License :: OSI Approved :: ISC License (ISCL)", "ISC"),
        (
            "License :: OSI Approved :: Python Software Foundation License",
            "PSF-2.0",
        ),
        (
            "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)",
            "MPL-2.0",
        ),
        ("License :: OSI Approved :: Apache Software License", "Apache-*"),
        ("License :: OSI Approved :: BSD License", "BSD-*"),
    ],
)
def test_a_clear_classifier_waits_for_the_text_to_be_read(
    scan, policy, classifier, guess
):
    rows = rows_of(scan, policy, [record(scan, classes=[classifier])])
    assert rows["pkg"].status == "pending"
    assert rows["pkg"].license == guess
    assert rows["pkg"].source == "classifier"
    assert "read" in rows["pkg"].reason


@pytest.mark.parametrize(
    "classifier",
    [
        "License :: OSI Approved",
        "License :: Other/Proprietary License",
        "License :: Public Domain",
        "License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
        "License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)",
        "License :: OSI Approved :: GNU Affero General Public License v3",
        "License :: OSI Approved :: Some New License",
    ],
)
def test_an_unclear_classifier_fails(scan, policy, classifier):
    rows = rows_of(scan, policy, [record(scan, classes=[classifier])])
    assert rows["pkg"].status == "fail"
    assert "classifier" in rows["pkg"].reason


def test_one_unclear_classifier_among_clear_ones_fails(scan, policy):
    rows = rows_of(
        scan,
        policy,
        [record(scan, classes=[MIT_CLASSIFIER, "License :: Public Domain"])],
    )
    assert rows["pkg"].status == "fail"


@pytest.mark.parametrize(
    "expression, field",
    [("MIT", None), (None, "MIT"), ("Apache-2.0", None)],
)
def test_a_classifier_that_contradicts_the_license_fails(
    scan, policy, expression, field
):
    other = (
        APACHE_CLASSIFIER if "MIT" in (expression or field) else MIT_CLASSIFIER
    )
    rows = rows_of(
        scan,
        policy,
        [record(scan, expression=expression, field=field, classes=[other])],
    )
    assert rows["pkg"].status == "fail"
    assert "contradict" in rows["pkg"].reason


@pytest.mark.parametrize(
    "expression, field, classifier",
    [
        ("MIT", None, MIT_CLASSIFIER),
        (None, "BSD-3-Clause", "License :: OSI Approved :: BSD License"),
        ("Apache-2.0 OR MIT", None, MIT_CLASSIFIER),
        ("MIT", None, "License :: OSI Approved :: Some New License"),
    ],
)
def test_a_classifier_that_agrees_or_says_nothing_clear_does_not_matter(
    scan, policy, expression, field, classifier
):
    rows = rows_of(
        scan,
        policy,
        [
            record(
                scan, expression=expression, field=field, classes=[classifier]
            )
        ],
    )
    assert rows["pkg"].status == "ok"


def test_the_classifier_lists_of_the_policy(policy):
    assert "License :: OSI Approved" in policy.classifiers_red
    assert "License :: Other/Proprietary License" in policy.classifiers_red
    assert "License :: Public Domain" in policy.classifiers_red
    assert "License :: OSI Approved :: GNU *" in policy.classifiers_red
    assert policy.classifiers[MIT_CLASSIFIER] == "MIT"
    assert not set(policy.classifiers) & set(policy.classifiers_red)


# ---------------------------------------------------------- the baseline


def baseline_text(**changes):
    values = {
        "package": "pkg",
        "spdx": "MIT",
        "since": "2026-12-01",
        "due": "2026-12-31",
    }
    values.update(changes)
    lines = ["[[pending]]"]
    lines += [f'{key} = "{value}"' for key, value in values.items()]
    return "\n".join(lines) + "\n"


def baseline_from(scan, tmp_path, text):
    path = tmp_path / "license-baseline.toml"
    path.write_text(text, encoding="utf-8")
    return scan.load_baseline(path)


def test_a_baseline_entry_has_a_date_and_a_term_of_30_days(scan, tmp_path):
    found = baseline_from(scan, tmp_path, baseline_text(package="My_Pkg"))
    assert found["my-pkg"].since == datetime.date(2026, 12, 1)
    assert found["my-pkg"].due == datetime.date(2026, 12, 31)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"due": "2027-01-15"}, "30 days"),
        ({"since": "yesterday"}, "since"),
        ({"due": "soon"}, "due"),
        ({"spdx": ""}, "spdx"),
        ({"package": ""}, "package"),
        ({"colour": "red"}, "colour"),
    ],
)
def test_a_bad_baseline_entry_is_refused(scan, tmp_path, changes, message):
    with pytest.raises(scan.LicenseScanError, match=message):
        baseline_from(scan, tmp_path, baseline_text(**changes))


def test_a_package_twice_in_the_baseline_is_refused(scan, tmp_path):
    with pytest.raises(scan.LicenseScanError, match="twice"):
        baseline_from(scan, tmp_path, baseline_text() + baseline_text())


def test_a_baseline_that_is_missing_is_empty_and_a_broken_one_is_refused(
    scan,
    tmp_path,
):
    assert scan.load_baseline(tmp_path / "nothing.toml") == {}
    with pytest.raises(scan.LicenseScanError, match="TOML"):
        baseline_from(scan, tmp_path, "= = =")


def test_the_real_baseline_file_is_valid(scan):
    scan.load_baseline(BASELINE_FILE)


def test_a_pending_package_inside_its_term_stays_pending(
    scan, policy, tmp_path
):
    base = baseline_from(scan, tmp_path, baseline_text())
    rows = rows_of(
        scan, policy, [record(scan, classes=[MIT_CLASSIFIER])], baseline=base
    )
    assert rows["pkg"].status == "pending"
    assert "2026-12-31" in rows["pkg"].reason


def test_a_pending_package_past_its_term_fails(scan, policy, tmp_path):
    base = baseline_from(
        scan, tmp_path, baseline_text(since="2026-11-01", due="2026-12-01")
    )
    rows = rows_of(
        scan, policy, [record(scan, classes=[MIT_CLASSIFIER])], baseline=base
    )
    assert rows["pkg"].status == "fail"
    assert "term" in rows["pkg"].reason


def test_the_term_ends_after_the_day_of_the_due_date(scan, policy, tmp_path):
    base = baseline_from(
        scan, tmp_path, baseline_text(since="2026-11-02", due="2026-12-02")
    )
    dists = [record(scan, classes=[MIT_CLASSIFIER])]
    today = scan.evaluate(dists, policy, [], "runtime", TODAY, baseline=base)
    later = scan.evaluate(
        dists,
        policy,
        [],
        "runtime",
        TODAY + datetime.timedelta(days=1),
        baseline=base,
    )
    assert today[0].status == "pending"
    assert later[0].status == "fail"


def test_a_pending_package_that_is_not_in_the_baseline_says_so(scan, policy):
    rows = rows_of(scan, policy, [record(scan, classes=[MIT_CLASSIFIER])])
    assert rows["pkg"].status == "pending"
    assert "baseline" in rows["pkg"].reason


def test_the_baseline_is_written_with_a_term_of_30_days(
    scan, policy, tmp_path
):
    kept = baseline_from(
        scan,
        tmp_path,
        baseline_text(package="old", since="2026-11-20", due="2026-12-20"),
    )
    rows = scan.evaluate(
        [
            record(scan, "new", classes=[MIT_CLASSIFIER]),
            record(scan, "old", classes=[MIT_CLASSIFIER]),
            record(scan, "fine", expression="MIT"),
        ],
        policy,
        [],
        "runtime",
        TODAY,
        baseline=kept,
    )
    target = tmp_path / "written.toml"
    scan.write_baseline(target, rows, kept, TODAY)
    written = scan.load_baseline(target)
    assert set(written) == {"new", "old"}
    assert written["new"].since == TODAY
    assert written["new"].due == TODAY + datetime.timedelta(days=30)
    assert written["old"].since == datetime.date(2026, 11, 20)


def test_a_package_that_is_no_longer_pending_leaves_the_baseline(
    scan, policy, tmp_path
):
    kept = baseline_from(scan, tmp_path, baseline_text(package="done"))
    rows = scan.evaluate(
        [record(scan, "done", expression="MIT")], policy, [], "runtime", TODAY
    )
    target = tmp_path / "written.toml"
    scan.write_baseline(target, rows, kept, TODAY)
    assert scan.load_baseline(target) == {}


# -------------------------------------------- pending on a branch and release


def pending_site(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "clear", "1.0", Classifier=MIT_CLASSIFIER)
    return site


def test_a_pending_package_is_a_warning_on_a_branch_and_a_failure_in_a_release(
    scan, tmp_path, capsys
):
    site = pending_site(tmp_path)
    baseline = tmp_path / "baseline.toml"
    args = ["--path", str(site), "--baseline", str(baseline)]
    assert run_main(scan, tmp_path, *args) == 0
    assert "pending" in capsys.readouterr().out
    assert run_main(scan, tmp_path, *args, "--release") == 1


def test_the_command_writes_the_baseline_and_then_reports_the_term(
    scan, tmp_path, capsys
):
    site = pending_site(tmp_path)
    baseline = tmp_path / "baseline.toml"
    args = ["--path", str(site), "--baseline", str(baseline)]
    assert run_main(scan, tmp_path, *args, "--write-baseline") == 0
    written = scan.load_baseline(baseline)
    assert written["clear"].due == TODAY + datetime.timedelta(days=30)
    capsys.readouterr()
    assert run_main(scan, tmp_path, *args) == 0
    assert "2027-01-01" in capsys.readouterr().out


# ------------------------------------------------ the profile tools, split


def test_tools_fail_only_on_agpl_sspl_proprietary_and_code_we_import(
    scan, policy
):
    dists = [
        record(scan, "lint", expression="GPL-3.0-only"),
        record(scan, "agpl", expression="AGPL-3.0-only"),
        record(scan, "sspl", expression="SSPL-1.0"),
        record(scan, "prop", expression="LicenseRef-Proprietary"),
        record(scan, "nc", expression="CC-BY-NC-4.0"),
        record(scan, "nolicense", top=("nolicense_mod",)),
        record(scan, "elsewhere", top=("elsewhere_mod",)),
        record(scan, "clear", classes=[MIT_CLASSIFIER]),
    ]
    rows = rows_of(
        scan, policy, dists, profile="tools", imported={"nolicense_mod"}
    )
    assert {n: r.status for n, r in rows.items()} == {
        "lint": "warn",
        "agpl": "fail",
        "sspl": "fail",
        "prop": "fail",
        "nc": "warn",
        "nolicense": "fail",
        "elsewhere": "warn",
        "clear": "pending",
    }
    assert "import" in rows["nolicense"].reason


def test_the_runtime_profile_fails_on_a_package_without_a_license(
    scan, policy
):
    dists = [record(scan, "elsewhere", top=("elsewhere_mod",))]
    assert rows_of(scan, policy, dists)["elsewhere"].status == "fail"


def test_the_names_imported_by_the_shipped_code_are_found(scan, tmp_path):
    package(
        tmp_path,
        {
            "beanie/a.py": b"import foo.bar\nfrom baz import x\nfrom . import local\nimport os, sys as s\n",
            "beanie/sub/b.py": b"from qux.deep import y\n",
            "beanie/broken.py": b"def (",
            "beanie/page.html": b"import nothing",
        },
    )
    assert scan.imported_names(tmp_path) == {"foo", "baz", "os", "sys", "qux"}


def test_the_top_level_names_of_a_package_are_read(scan, tmp_path):
    make_dist(tmp_path, "listed", "1.0", License_Expression="MIT")
    (tmp_path / "listed-1.0.dist-info" / "top_level.txt").write_text(
        "listed_mod\nother_mod\n", encoding="utf-8"
    )
    make_dist(tmp_path, "recorded", "1.0", License_Expression="MIT")
    (tmp_path / "recorded-1.0.dist-info" / "RECORD").write_text(
        "recorded_pkg/__init__.py,,\nrecorded_pkg/x.py,,\nsingle.py,,\n"
        "recorded-1.0.dist-info/METADATA,,\n",
        encoding="utf-8",
    )
    # the installed files are listed by RECORD only when they are on disk
    (tmp_path / "recorded_pkg").mkdir()
    (tmp_path / "recorded_pkg" / "__init__.py").write_text("", "utf-8")
    (tmp_path / "recorded_pkg" / "x.py").write_text("", "utf-8")
    (tmp_path / "single.py").write_text("", "utf-8")
    found = {d.name: d for d in scan.read_dists([tmp_path])}
    assert found["listed"].top_level == ("listed_mod", "other_mod")
    assert found["recorded"].top_level == ("recorded_pkg", "single")


def test_the_command_takes_the_imports_from_the_root(scan, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    make_dist(site, "lint", "1.0", License_Expression="GPL-3.0-only")
    make_dist(site, "nolicense", "1.0")
    (site / "nolicense-1.0.dist-info" / "top_level.txt").write_text(
        "nolicense_mod\n", encoding="utf-8"
    )
    root = package(
        tmp_path / "root", {"beanie/a.py": b"import nolicense_mod\n"}
    )
    args = ["--path", str(site), "--profile", "tools", "--root", str(root)]
    assert run_main(scan, tmp_path, *args) == 1
    (root / "beanie" / "a.py").write_text("import os\n", encoding="utf-8")
    assert run_main(scan, tmp_path, *args) == 0


# ----------------------------------------------------- a signed exception


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"license_url": ""}, "license_url"),
        ({"license_url": "ftp://example.org/LICENSE"}, "license_url"),
        ({"license_sha256": "abc"}, "license_sha256"),
        ({"read_on": "later"}, "read_on"),
        ({"template_spdx": ""}, "template_spdx"),
        ({"matches_pypi": "maybe"}, "matches_pypi"),
    ],
)
def test_an_exception_needs_the_text_that_was_read(
    scan, policy, tmp_path, changes, message
):
    with pytest.raises(scan.LicenseScanError, match=message):
        exceptions_from(scan, tmp_path, exception_text(**changes))


def test_an_exception_for_a_pending_package_turns_it_into_an_exception(
    scan, policy, tmp_path
):
    found = exceptions_from(
        scan, tmp_path, exception_text(spdx="MIT", template_spdx="MIT")
    )
    rows = rows_of(
        scan, policy, [record(scan, classes=[MIT_CLASSIFIER])], found
    )
    assert rows["pkg"].status == "exception"
    assert "read on 2026-12-02" in rows["pkg"].reason


def test_a_policy_without_a_term_for_pending_packages_is_refused(
    scan, tmp_path
):
    text = POLICY_FILE.read_text(encoding="utf-8")
    broken = tmp_path / "policy.toml"
    broken.write_text(
        text.replace("pending_days = 30", 'pending_days = "soon"'),
        encoding="utf-8",
    )
    with pytest.raises(scan.LicenseScanError, match="pending_days"):
        scan.load_policy(broken)


def test_a_pending_package_past_its_term_keeps_its_entry_in_the_baseline(
    scan, policy, tmp_path
):
    kept = baseline_from(
        scan, tmp_path, baseline_text(since="2026-11-01", due="2026-12-01")
    )
    rows = scan.evaluate(
        [record(scan, classes=[MIT_CLASSIFIER])],
        policy,
        [],
        "runtime",
        TODAY,
        baseline=kept,
    )
    assert rows[0].status == "fail"
    target = tmp_path / "written.toml"
    scan.write_baseline(target, rows, kept, TODAY)
    written = scan.load_baseline(target)
    assert written["pkg"].since == datetime.date(2026, 11, 1)
