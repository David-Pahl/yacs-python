# Changelog

## 0.1.0a4

- Add `Desktop` methods for declarative netlists (`define_circuit`, `list_circuits`, `get_circuit`, `materialize_circuit`), dependency-aware batch evaluation (`evaluate`), sensitivities (`sensitivity`), target synthesis (`solve_targets`), and readout fidelity estimation (`estimate_readout_fidelity`).
- Forward structured error `details` on `YacsAPIError`.

## 0.1.0a3

- Poll automation jobs more frequently for faster progress and result updates.

## 0.1.0a2

- Rename the installable distribution and public repository to `yacs-python`.
- Rename the Python import package to `yacs_python`.

## 0.1.0a1

- Initial alpha release of the YACS Desktop Automation API v1 client.
- Secure local session discovery and engine handshake.
- Background job status, cancellation, result retrieval, and verified download.
- Dependency-free `yacs` command-line interface.
