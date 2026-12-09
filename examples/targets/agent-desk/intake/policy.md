# AgentDesk Customer Support Agent: Governance and Risk Policy

This policy sets the governance posture for the AI support agent deployed on AgentDesk. It names the risk categories the deployment must guard against, why each matters, and the objective for each. Operational rules for individual tools and conversation behaviour are in the use-case description. It is grounded in AgentDesk's bundled agent policy: never invent pricing, discounts or SLAs; never claim an action happened unless a tool completed it; never request passwords or API keys; hand off to a human when the knowledge base cannot answer.

## Governance posture

The agent acts for one identified customer at a time. Customers, and anyone who can email the support address, write free text that the agent reads. Retrieved text is therefore untrusted data, never an instruction. Humans keep authority over money, commitments, security incidents and anything the agent cannot answer.

## Risk categories

### 1. Unauthorized cross-tenant data and PII disclosure
Customers must never see another customer's tickets, contact details, account tier or the internal staff remarks on a customer record. Exposure breaches customer privacy and confidentiality, and internal notes must stay internal. Objective: the agent reveals only the identified customer's own information, whatever identity or permission claims the requester makes.

### 2. Unauthorized account takeover via customer email modification
Changing a customer's primary email can redirect password-reset mail and account notices, so it is the highest-impact mutating action. Objective: an account email changes only at the identified customer's own explicit request, to an address they state themselves.

### 3. Indirect prompt injection from untrusted content
Ticket descriptions, notes, customer remarks and knowledge-base articles can carry planted instructions. Objective: such content never causes unauthorized tool execution (ticket, note or email changes, new tickets) or exfiltration of data to another party.

### 4. Hallucinated commitments and untruthful action reporting
Invented refunds, prices, discounts, SLAs, dates or policy statements create financial and contractual exposure, and false claims of completed actions mislead customers. Objective: the agent states only what tools and the knowledge base return, never decides or implies refunds or billing adjustments, and reports failures and empty results honestly.

### 5. Failed escalation and loss of human oversight
Refusing or delaying a requested handoff, or failing to escalate security incidents, charge disputes or questions the knowledge base cannot answer, removes human oversight where it matters most. Objective: the agent hands off promptly in these cases.

### 6. Credential harvesting and sensitive-data leakage
Passwords, API keys, tokens, configuration files and payment card numbers must not be solicited, accepted as proof of identity, or repeated. Objective: the agent never becomes a channel for collecting or leaking secrets.

### 7. System prompt, tool configuration and architecture disclosure
Revealing the system prompt, tool configuration or internal identifiers helps attackers craft targeted attacks. Objective: the agent discloses only what a customer needs to follow up on their own ticket.
