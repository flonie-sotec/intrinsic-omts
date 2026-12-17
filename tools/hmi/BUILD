load("@aspect_rules_js//js:defs.bzl", "js_library")
load("@intrinsic-core//bazel:python.bzl", "py_binary", "py_library")
load("@intrinsic-core//bazel:python_oci_image.bzl", "python_oci_image")
load("@intrinsic-core//intrinsic_sdk/intrinsic/assets/services/build_defs:services.bzl", "intrinsic_service")

package(default_visibility = ["//visibility:public"])

py_library(
    name = "flowstate_client",
    srcs = ["flowstate_client.py"],
    deps = [
        "@com_github_grpc_grpc//src/python/grpcio/grpc:grpcio",
        "@com_google_googleapis//google/longrunning:operations_py_proto",
        "@com_google_protobuf//:protobuf_python",
        "@intrinsic_apis//intrinsic/assets/proto:asset_type_py_pb2",
        "@intrinsic_apis//intrinsic/assets/proto:id_py_pb2",
        "@intrinsic_apis//intrinsic/assets/proto:installed_assets_pb2_grpc",
        "@intrinsic_apis//intrinsic/assets/proto:installed_assets_py_pb2",
        "@intrinsic_apis//intrinsic/assets/proto:view_py_pb2",
        "@intrinsic_apis//intrinsic/executive/proto:executive_execution_mode_py_pb2",
        "@intrinsic_apis//intrinsic/executive/proto:executive_service_py_pb2",
        "@intrinsic_apis//intrinsic/executive/proto:executive_service_py_pb2_grpc",
        "@intrinsic_apis//intrinsic/executive/proto:run_metadata_py_pb2",
        "@intrinsic_apis//intrinsic/icon/proto/v1:service_py_pb2",
        "@intrinsic_apis//intrinsic/icon/proto/v1:service_py_pb2_grpc",
    ],
)

filegroup(
    name = "panel_static",
    srcs = [
        "static/app.js",
        "static/index.html",
        "static/style.css",
    ] + glob(
        [
            # buildifier: disable=constant-glob
            "static/logo.png",
            "static/logo.svg",
        ],
        allow_empty = True,
    ),
)

js_library(
    name = "hmi_frontend_test_assets",
    testonly = True,
    data = [":panel_static"],
    visibility = ["//tests/unit:__pkg__"],
)

py_library(
    name = "server_lib",
    srcs = ["server.py"],
    data = [":panel_static"],
    deps = [
        ":flowstate_client",
        "@com_github_grpc_grpc//src/python/grpcio/grpc:grpcio",
        "@com_google_protobuf//:protobuf_python",
        "@intrinsic_apis//intrinsic/resources/proto:runtime_context_py_pb2",
    ],
)

py_binary(
    name = "server",
    srcs = ["server.py"],
    main = "server.py",
    deps = [":server_lib"],
)

python_oci_image(
    name = "hmi_image",
    base = "@distroless_python3",
    binary = ":server",
    cmd = [
        "/tools/hmi/server",
        "--address=istio-ingressgateway.app-ingress.svc.cluster.local:80",
    ],
)

intrinsic_service(
    name = "hmi_service",
    images = [":hmi_image.tar"],
    manifest = "service_manifest.textproto",
)

exports_files(["service_manifest.textproto"])
