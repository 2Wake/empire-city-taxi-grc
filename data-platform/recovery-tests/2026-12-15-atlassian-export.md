# Atlassian export 2026-12-15: Q4 2026 (POL-15; GOV-158; control ECT-BC-03)

First quarterly export of Jira and Confluence, stored outside Atlassian. Performed by the maintainer in
the Head of Platform / SRE role (`platform-sre`, the ECT-BC-03 control owner) in the Atlassian web UI,
following the steps in GOV-158 (step B corrected the same day: XML isn't offered, so CSV and HTML).
Checked by Claude Code, read-only.

## What was exported

| File | Size (bytes) | Saved (New York) | SHA-256 |
|---|---:|---|---|
| `ect-jira.csv` | 544,825 | 2026-12-15 15:59 | `081c0943d8b085d8a73f848db80e9d863b456ce3eb3318d68f5719cc9ea7a89c` |
| `ect-confluence-csv.zip` | 2,386,880 | 2026-12-15 15:49 | `8551763a8714073e336966644b703a221d15d2514be5c5f4a0ed7b13d4742d6c` |
| `ect-confluence-html.zip` | 517,707 | 2026-12-15 15:57 | `2c6a91878c3fe3ed744f78dd611b41667d7cb070a8cb9485d479fdd6937a540b` |

- **Jira:** projects GOV and SI, all fields, CSV.
- **Confluence:** space ECTG, exported twice. The **CSV** export is the restore copy: Atlassian's Cloud
  replacement for XML, which can be imported into Confluence Cloud and includes comments and attachments.
  The **HTML** export is the readable copy, which opens in a browser without Confluence.

The checksums let any later copy be checked against these files. No file content is kept in this
repository, which is public.

## Where the copies are

1. The maintainer's laptop (Downloads folder).
2. The maintainer's private iCloud Drive: a different provider from Atlassian, and a different device.

The iCloud copy is **reported by the maintainer**. Claude couldn't see it, because macOS blocks the
terminal from reading iCloud Drive, so its checksums weren't compared.

## Completeness check

Counts in the files against live Atlassian on 2026-12-15 (Jira JQL and Confluence CQL counts):

| Item | In the export | Live | Match |
|---|---:|---:|---|
| Jira GOV issues | 211 (GOV-1 to GOV-211) | 211 | yes |
| Jira SI issues | 0 | 0 (no incidents yet) | yes |
| Confluence pages (latest versions) | 60 | 60 | yes |
| Confluence blog posts | 12 | 12 | yes |
| Confluence comments | 152 | 152 | yes |

- **Spot checks in the Confluence CSV:** DOC-12 charter (page 3276801), its approval comment (3309569),
  the 12-01 council minutes (1310722), the Policy Register (65685), the acknowledgment post (950312) and
  the STD-02 vote page (2392065) are all present.
- **The HTML copy** has all 60 pages, but **no blog posts and no comments.** That's how Atlassian's HTML
  export works. The approval comments (STD-01 s8) and staff acknowledgments (comments on blog posts)
  exist only in the CSV copy.
- Both zip files open and pass an integrity test. The Confluence CSV export also holds page history
  (earlier versions and drafts), labels, permissions and the one attachment.

## What this test does and doesn't show

- **Shows:** a complete, readable copy of Jira and Confluence as of 2026-12-15 exists outside Atlassian,
  on two devices. POL-15 sets the Jira and Confluence RPO as "the last quarterly export", so the RPO is
  now 2026-12-15 instead of "no export".
- **Doesn't show:** that it can be **restored.** Nothing was imported back into Confluence or Jira.
  Importing the Confluence CSV needs a separate Confluence Cloud site. Until that's tried, the restore
  time is unknown. This record counts as the "files open and are complete" check, not a restore test.

## Next

- **Next export:** Q1 2027, due 2027-03-31 (a new task under GOV-184).
- **Open:** a restore test of the Confluence CSV into a separate site, for the yearly POL-15 statement 8
  check.
