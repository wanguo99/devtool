# Validation

Generic acceptance is performed by `./devtool test`, `./devtool build binary`, `./devtool test binary`, and, when delivery adapters change, the opt-in `./devtool test docker`. These use synthetic repositories and controlled inputs. Project-specific acceptance and configuration files belong in the respective application repositories; previous migration records remain in Git history.
