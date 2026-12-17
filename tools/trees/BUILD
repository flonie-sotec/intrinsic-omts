load("@intrinsic-core//bazel:python.bzl", "py_binary", "py_library")

package(default_visibility = ["//visibility:public"])

py_library(
    name = "save_trees_lib",
    srcs = ["save_trees.py"],
    deps = [
        "//src:omts_app_lib",
        "//src/core:config",
        "//src/core:types",
        "//src/hardware:gripper",
        "//src/hardware:machine",
        "//src/utils:world_utils",
        "@intrinsic-core//intrinsic_sdk/intrinsic/solutions:behavior_tree",
        "@intrinsic-core//intrinsic_sdk/intrinsic/solutions:deployments",
    ],
)

py_binary(
    name = "omts_save_trees",
    srcs = ["save_trees.py"],
    data = ["//configs:all_configs"],
    main = "save_trees.py",
    deps = [
        ":save_trees_lib",
    ],
)
