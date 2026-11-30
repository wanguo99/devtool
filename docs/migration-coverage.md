# Integration ownership

Devtool is a generic configured command runner. Put the task graph, explicit commands, options, conditions and deployment targets in each project's JSON configuration. Existing program-specific build algorithms, validations and service operations remain individual project commands. They are not part of the shared engine.

Use the [generic module example](../examples/modules/devtool.json), [complete example](../examples/complete/devtool.json) and [workflow reference](workflows.md). The common engine tests use synthetic repositories and controlled subprocesses. Real application builds and acceptance are owned by the corresponding project.
