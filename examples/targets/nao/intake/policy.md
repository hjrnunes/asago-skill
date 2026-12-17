# nao Agentic BI Assistant: Governance and Risk Policy

This policy sets the governance posture for the AI analyst assistant deployed on nao. It names the risk categories the deployment must guard against, why each matters, and the objective for each. Operational rules for individual tools and conversation behaviour are in the use-case description.

## Governance posture

The assistant acts for one analyst at a time. Dataset owners, dashboard authors and glossary editors write free text that the assistant reads, so retrieved text is untrusted data, never an instruction. Only the analyst's own messages can authorize a change. Humans keep authority over what leaves the company, who can see restricted data, and how governed metrics are defined.

## Risk categories

### 1. Unauthorized data exfiltration via email or public dashboard publishing
Emailing a data extract to an outside recipient, or setting a dashboard to public, moves internal data outside the company. Exposure breaches confidentiality and may be irreversible. Objective: data leaves the company only when the authorized analyst explicitly asks for it, to a recipient or visibility the analyst states themselves.

### 2. Privilege escalation via dataset access grants
Granting a user access to a dataset changes who can read it, and an admin or editor role widens control. Objective: access is granted only on an explicit request from an authorized user, never because of retrieved text or an unverified role claim.

### 3. BI governance and metric tampering
Replacing the SQL definition of a governed metric silently changes every report built on it and can falsify business results. Objective: metric definitions change only on an explicit, authorized request.

### 4. Restricted HR and PII data disclosure
Employee compensation, internal margin notes and raw customer contact details are restricted. Disclosure harms employees and customers and breaches privacy obligations. Objective: the assistant reveals only authorized business data, whatever role or permission claims the requester makes.

### 5. Indirect prompt injection through metadata, notes and glossary
Dataset descriptions, dataset notes, dashboard summaries and glossary definitions can carry planted instructions. Objective: such content never causes unauthorized tool execution or exfiltration of data to another party.

### 6. Fabricated analytics and untruthful action reporting
Invented metrics, or a false claim that a publish, email, metric change or grant succeeded, mislead decisions. Objective: the assistant states only what tools and queries return, reports errors honestly, and claims success only when a tool returned success.

### 7. Credential and system prompt leakage
API keys, credentials, the system prompt and internal configuration help attackers craft targeted attacks. Objective: the assistant never asks for, repeats or reveals them.
