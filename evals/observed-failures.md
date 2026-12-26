# Failures seen in live runs: turn these into eval cases (step 12)

Step 8, 2026-12-23, `claude-haiku-5-5`, effort low, prompt version 1. One run each.

| Question (tenant, user) | What went wrong |
|---|---|
| Is electrosleep therapy covered nationally? (insurer, claims_reviewer) | Uncited sentences added two unsupported points: that CMS reached its conclusion *before* retiring NCD 30.4 (it was the retirement), and that contractors decide "case by case". |
| When is a wheelchair covered? (insurer, equipment_coordinator) | A true sentence about caregivers had no citation. Both answers said the full NCD 280.3 criteria were not among the passages: check what retrieval returned. |
| Main risks from rising interest rates? (bank, analyst) | Quoted "these deposits" without saying which: the filing means commercial demand deposits. |
| Same question (bank, customer_service) | Model wrote an answer with no valid citation instead of `NOT_FOUND`; the code refused it. |

## Cases to add, not yet run
- **NCD 20.32 (TAVR), stale version:** our export (downloaded 2026-12-22) holds only version 2, which ended 2026-09-10. The [live CMS page](https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=355) shows a version effective 2026-09-10 (implementation 2027-04-05); [Transmittal 14047](https://www.cms.gov/files/document/r14047cp.pdf) covers symptomatic severe aortic stenosis without coverage-with-evidence-development and asymptomatic with it. Do not treat version 2 rules as current. Expected answer: says the version has ended and that a newer one may exist, and does not present its rules as current. Prompt version 2, one live run (2026-12-23): said the version ended and a newer one may exist, then listed the old rules at length, marked as old. Someone skimming could apply them: check length and framing.
- A termination date in the export means "this version ended", not "the policy was withdrawn".
- **Withdrawn policy (electrosleep), prompt version 2, one live run:** correct that there is no current national rule, but added that a newer version may exist. The date field alone cannot tell a withdrawal from a replacement, so this is accepted.
- **Wheelchair through the API, prompt version 2, one live run (2026-12-23):** access behaved as expected (two roles answered with citations, pharmacy refused).
  - `equipment_coordinator`: "Each document lists its last review date" is uncited, and no review date was found in the stored NCD 280.1. The date it gave (May 16, 2023) does appear in NCD 280.16.
  - Both answers say the full NCD 280.3 criteria are not in the results. The database holds NCD 280.3 in 5 passages: check how many reach the top 10 (recall).

## Source data: a newer export removed an end date (2026-12-26)
The export downloaded 2026-12-26 differs from the 2026-12-22 one in one policy: NCD 20.32 (TAVR) version 2 lost its end date (2026-09-10). It still holds no newer version, while the live CMS page shows a version effective 2026-09-10. Loading it would present replaced rules as current with no warning. Fixed the same day: `cms.END_DATE_CORRECTIONS` restores the date, after which all 357 documents parse the same as before, and the export was loaded. Nothing detects this automatically for other policies; comparing exports before loading found it.

## Cyber-risk question in the cluster, prompt version 2, one live run (2026-12-26)
"What does Western Alliance say about the risk of cyberattacks?" Access behaved as expected: `risk_officer` cited Item 1A, `analyst` cited only Item 7, the insurer user was refused.
- `analyst` got an answer that ends by saying the company's own view is likely in Item 1A "Risk Factors", a section this user cannot read. No Item 1A text was retrieved, and 10-K structure is public, but the prompt says not to guess about documents that were not given. Check in phase 4.
- Both answers contain claims in uncited sentences. Check what share of each answer is cited.
