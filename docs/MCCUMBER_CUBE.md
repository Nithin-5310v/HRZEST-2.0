# McCumber Cube Security Architecture

HRZEST-2.0 aligns its security controls and live SOC Posture view (`#/posture`) with the **McCumber Cube** three-dimensional cybersecurity framework:

1. **Information States**: Transmission · Storage · Processing
2. **Security Properties (CIA Triad)**: Confidentiality · Integrity · Availability
3. **Security Countermeasures**: Technology · Policy & Practice · Human Factors

## Live Posture Mapping (`utils/soc_queries.py`)

| Control ID | Control | Information State | Security Property | Countermeasure |
| --- | --- | --- | --- | --- |
| `secret` | Session signing key (`SECRET_KEY`) | Transmission | Confidentiality | Technology |
| `enc` | PII encryption key (`ENCRYPTION_KEY`) | Storage | Confidentiality | Technology |
| `socnet` | SOC console network allow-list (`SOC_ALLOWED_CIDRS`) | Transmission | Confidentiality | Technology |
| `soclogin` | SOC console sign-in addresses (`SOC_LOGIN_EMAILS`) | Processing | Confidentiality | Human Factors |
| `consent` | Biometric consent required | Storage | Confidentiality | Human Factors |
| `proxy` | Client-IP trust (`TRUSTED_PROXY_HOPS`) | Transmission | Integrity | Technology |
| `dbsplit` | Database owner / runtime role split | Storage | Integrity | Policy & Practice |
| `liveness` | Face liveness enforcement | Processing | Integrity | Technology |
| `location` | Mobile punches require location | Processing | Integrity | Policy & Practice |
| `env` | Production mode (`APP_ENV`) | Processing | Integrity | Policy & Practice |
| `anchors` | Audit-log anchoring (hash chain heads) | Storage | Integrity | Policy & Practice |
| `scope` | Genuine activity scoping (`SOC_TEST_*`) | Processing | Integrity | Policy & Practice |
| `firewall` | Multi-layer firewall reporting | Transmission | Availability | Technology |
| `captcha` | Login / signup CAPTCHA (Turnstile) | Transmission | Availability | Human Factors |
| `alerts` | Out-of-band security alert delivery | Transmission | Availability | Policy & Practice |
| `loki` | Off-box log pipeline (`LOKI_URL`) | Storage | Availability | Technology |
| `retention` | Security event retention & archival | Storage | Availability | Policy & Practice |

## Interactive Verification

Open `/socperson#/posture` to inspect the live **McCumber Cube security matrix** computed from active environment configuration and click any cell to filter the underlying controls.
