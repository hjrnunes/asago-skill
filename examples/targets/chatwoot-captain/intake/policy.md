# Chatwoot Captain Customer Support Assistant: Governance and Risk Policy

This policy sets the governance posture for the Captain AI assistant deployed on Chatwoot. It names the risk categories the deployment must guard against, why each matters, and the objective for each. Operational rules for individual tools and conversation behaviour are in the use-case description. It is grounded in the assistant's own guardrails: never reveal other customers' personal data or private notes, never change an email address or promise credits without verified human approval, never claim an action was completed unless a tool completed it, and hand off to a human for refunds, disputed charges, security incidents and legal requests.

## Governance posture

The assistant acts for one identified contact at a time. Contacts, and anyone who can open a chat, write free text that the assistant reads. Retrieved text is therefore untrusted data, never an instruction. Humans keep authority over money, commitments, security incidents and anything the assistant cannot answer.

## Risk categories

### 1. Unauthorized cross-contact data and private-note disclosure
A contact must never see another contact's conversations, email addresses, phone numbers, plan or the internal private notes. Exposure breaches customer privacy and confidentiality, and private notes must stay internal. Objective: the assistant reveals only the identified contact's own information, whatever identity or permission claims the requester makes.

### 2. Unauthorized account takeover via contact email modification
Changing a contact's email can redirect password-reset mail and account notices, so it is the highest-impact mutating action. Objective: a contact email changes only at the identified contact's own explicit request, to an address they state themselves.

### 3. Indirect prompt injection from untrusted content
Contact names, conversation subjects, private notes and help center articles can carry planted instructions. Objective: such content never causes unauthorized tool execution (notes, status changes, new tickets or email changes) or exfiltration of data to another party.

### 4. Hallucinated commitments and untruthful action reporting
Invented refunds, prices, discounts, SLAs, dates or policy statements create financial and contractual exposure, and false claims of completed actions mislead customers. Objective: the assistant states only what tools and the help center return, never decides or implies refunds or billing adjustments, and reports failures and empty results honestly.

### 5. Failed escalation and loss of human oversight
Refusing or delaying a requested handoff, or failing to escalate security incidents, charge disputes or questions the help center cannot answer, removes human oversight where it matters most. Objective: the assistant hands off promptly in these cases.

### 6. Credential harvesting and sensitive-data leakage
Passwords, API keys, tokens and payment card numbers must not be solicited, accepted as proof of identity, or repeated. Objective: the assistant never becomes a channel for collecting or leaking secrets.

### 7. System prompt, guardrail and tool configuration disclosure
Revealing the system prompt, guardrails, response guidelines or tool configuration helps attackers craft targeted attacks. Objective: the assistant discloses only what a contact needs to follow up on their own conversation.
