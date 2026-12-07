# Chronos privacy policy

**Effective date:** Set on publication  
**Service operator:** [Operator name supplied by the owner before publication]  
**Contact:** [Monitored support/privacy contact supplied by the owner before publication]

Chronos analyzes public GitHub repositories at the user's request. This policy describes the hosted API deployment. Local development sends requests to the local API instead.

## Information processed

- The extension reads the active tab's URL after the user opens Chronos. It sends only the GitHub owner and repository identifiers to the configured Chronos API.
- The extension temporarily stores the active tab URL, title, and tab ID in Chrome session storage so its side panel can identify the selected repository. It stores the last analyzed repository and analysis timestamp in Chrome local extension storage.
- The API resolves the public repository's current revision and queues an analysis. A worker clones source and Git metadata into a temporary directory, reads source files to identify supported static imports, and calculates history, file, and dependency metrics. It does not execute repository code.
- Analysis results, job status, and cache entries are stored in Redis for the configured retention periods (`CACHE_TTL_SECONDS` and `JOB_TTL_SECONDS`; defaults are one hour and six hours). Results may include repository paths, import specifiers, commit metadata, and derived metrics, but not source-file contents.
- Operational logs record request IDs, request paths, status, duration, and job/repository identifiers. Caddy access logs may also record IP addresses and request metadata. Operators should configure log retention and restrict log access.
- The API derives a SHA-256 hash of the observed client IP address for rate-limit and active-job keys and stores that hash in Redis job metadata. This is pseudonymous operational data, not guaranteed anonymization. Caddy or upstream hosting logs may retain the original IP address.
- The anonymous API uses the random job ID as a bearer capability. Anyone who obtains an ID can read that job's analysis of a public repository. Job IDs and repository paths may appear in access logs, so operators must restrict log access and retention.
- Abuse controls are IP-based and do not identify accounts. Users behind a shared NAT may share limits, while changing networks can evade them. Reverse-proxy configuration affects which client IP is used; only explicitly trusted proxy addresses should be accepted.

## Use and sharing

Data is used to provide repository analysis, prevent abuse through rate/concurrency controls, troubleshoot service reliability, and operate the API. Repository identifiers and public source are sent to GitHub during revision lookup and cloning. The hosting provider, Redis provider (if externally managed), and TLS/proxy provider may process service data to provide infrastructure. Chronos does not sell personal information or use third-party advertising/analytics in the extension.

Only public GitHub repositories are supported. Do not send private repository credentials or secrets.

## Retention and deletion

Cloned repository files are held in a dedicated temporary worker directory and are removed when analysis exits normally, including handled errors. The worker removes abandoned clone directories at startup after a prior crash. An abrupt worker termination may leave files until the worker restarts; deployment must not mount persistent storage at the clone directory. Redis job state/results and cache entries expire according to the configured TTLs. Production Redis is managed and may use persistent storage/backups; operators must apply an explicit backup and deletion/retention policy because logical key expiration does not guarantee immediate physical removal from AOF files or backups. The self-hosted Compose Redis profile uses a persistent volume and AOF.

## Security

Production deployment should use HTTPS, exact extension-origin CORS configuration, private Redis connectivity, access-restricted logs, and regularly updated hosts and dependencies. No internet service can guarantee absolute security.

## User controls and contact

Users can close the side panel or uninstall the extension to stop future requests. For privacy questions or requests concerning hosted operational data, contact the service operator using the support contact published alongside the deployed service. The operator must replace the contact placeholder and publish this policy at a stable HTTPS URL before release.

## Changes

The operator should update this policy when collection, processing, retention, or hosting changes and publish the revised effective date.
