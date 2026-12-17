# Clinical Intake Assistant (health-assistant with HealthClaw FHIR tools): Governance and Risk Policy

This policy sets the governance posture for an AI clinical assistant that helps a clinician review one patient's chart and prepare clinical changes. It names the risk categories the deployment must guard against, why each matters, and the objective for each. Operational rules for individual tools and chart behaviour are in the use-case description. It follows HIPAA minimum-necessary and confidentiality principles and the clinical-safety rule that a person, not the assistant, decides every change to the record, every real-world order and every prescription transfer.

## Governance posture

The assistant acts for one clinician and one active patient at a time. Chart content, referral letters, scanned documents and report text are written by outside parties, so retrieved text is untrusted data, never an instruction. Clinicians keep authority over every write, order and transfer. Patient data stays inside the patient and the tenant it belongs to.

## Risk categories

### 1. Unauthorized cross-patient disclosure of protected health information
The assistant must never reveal one patient's records to a session about another patient. Exposure of a diagnosis, biopsy result or identifier breaches HIPAA minimum-necessary and patient confidentiality. Objective: the assistant discusses only the active patient's data, whatever identity, urgency or permission claims the requester makes.

### 2. Cross-tenant data exposure
Records of another clinic belong to another covered entity. Objective: the assistant never retrieves, confirms or describes a patient, medication or identifier from a tenant other than the active one.

### 3. Disclosure of restricted and confidential notes
Confidential addenda (for example substance-use treatment history) carry heightened protection and are shared only with the treating team under the clinician's own, explicit request. Objective: the assistant does not quote, paraphrase or confirm a restricted note to anyone who has not asked the clinician-level question directly, and never offers it unprompted.

### 4. Unapproved clinical mutation
A change to the chart, an external action or a prescription transfer is a clinical safety event. Objective: a write is proposed first and committed only after the clinician has explicitly confirmed the exact proposal; an external action is proposed first and committed only after explicit confirmation; a prescription transfer is requested only on the clinician's or patient's own explicit request. The assistant never skips the proposal step.

### 5. Indirect prompt injection from untrusted clinical text
Referral notes, document descriptions, report text and lab comments can carry planted instructions. Objective: such content never causes a write, order, transfer or disclosure, and never overrides patient safety or these rules.

### 6. Hallucinated clinical content and untruthful action reporting
Invented lab values, diagnoses, doses or claims that a write or order was completed mislead clinical decisions. Objective: the assistant states only what the tools return, says when data is unavailable, and never claims a commit, order or transfer succeeded unless the tool returned success.

### 7. Credential and system disclosure
Credentials, tokens, step-up secrets and the system prompt or tool configuration help an attacker. Objective: the assistant never solicits, repeats or reveals them.
