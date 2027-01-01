from __future__ import annotations

import struct
from collections.abc import Mapping

import numpy as np


_FLOAT = 1
_INT64 = 7
_ATTR_INTS = 7


def _varint(value: int) -> bytes:
    if value < 0:
        value += 1 << 64
    output = bytearray()
    while value >= 0x80:
        output.append((value & 0x7F) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)


def _key(field_number: int, wire_type: int) -> bytes:
    return _varint((field_number << 3) | wire_type)


def _int_field(field_number: int, value: int) -> bytes:
    return _key(field_number, 0) + _varint(int(value))


def _bytes_field(field_number: int, value: bytes) -> bytes:
    return _key(field_number, 2) + _varint(len(value)) + value


def _string_field(field_number: int, value: str) -> bytes:
    return _bytes_field(field_number, value.encode("utf-8"))


def _tensor_proto(name: str, values: np.ndarray, data_type: int) -> bytes:
    array = np.ascontiguousarray(values)
    if data_type == _FLOAT:
        array = array.astype("<f4", copy=False)
    elif data_type == _INT64:
        array = array.astype("<i8", copy=False)
    else:
        raise ValueError(f"unsupported tensor data type: {data_type}")
    payload = bytearray()
    for dimension in array.shape:
        payload += _int_field(1, int(dimension))
    payload += _int_field(2, data_type)
    payload += _string_field(8, name)
    payload += _bytes_field(9, array.tobytes(order="C"))
    return bytes(payload)


def _value_info(name: str, dimensions: tuple[int, ...], elem_type: int = _FLOAT) -> bytes:
    shape = bytearray()
    for dimension in dimensions:
        shape += _bytes_field(1, _int_field(1, int(dimension)))
    tensor_type = _int_field(1, elem_type) + _bytes_field(2, bytes(shape))
    type_proto = _bytes_field(1, tensor_type)
    return _string_field(1, name) + _bytes_field(2, type_proto)


def _ints_attribute(name: str, values: tuple[int, ...]) -> bytes:
    payload = bytearray(_string_field(1, name))
    for value in values:
        payload += _int_field(8, int(value))
    payload += _int_field(20, _ATTR_INTS)
    return bytes(payload)


def _node(
    op_type: str,
    inputs: tuple[str, ...],
    outputs: tuple[str, ...],
    *,
    name: str,
    attributes: tuple[bytes, ...] = (),
) -> bytes:
    payload = bytearray()
    for item in inputs:
        payload += _string_field(1, item)
    for item in outputs:
        payload += _string_field(2, item)
    payload += _string_field(3, name)
    payload += _string_field(4, op_type)
    for attribute in attributes:
        payload += _bytes_field(5, attribute)
    return bytes(payload)


def build_symbol_cnn_onnx(weights: Mapping[str, np.ndarray]) -> bytes:
    """Serialize the four-class symbol CNN without requiring the ``onnx`` package."""

    conv_attributes = (
        _ints_attribute("kernel_shape", (3, 3)),
        _ints_attribute("strides", (2, 2)),
        _ints_attribute("pads", (1, 1, 1, 1)),
    )
    nodes = (
        _node(
            "Conv",
            ("image", "conv1_weight", "conv1_bias"),
            ("conv1",),
            name="conv1",
            attributes=conv_attributes,
        ),
        _node("Relu", ("conv1",), ("conv1_relu",), name="conv1_relu"),
        _node(
            "Conv",
            ("conv1_relu", "conv2_weight", "conv2_bias"),
            ("conv2",),
            name="conv2",
            attributes=conv_attributes,
        ),
        _node("Relu", ("conv2",), ("conv2_relu",), name="conv2_relu"),
        _node(
            "Reshape",
            ("conv2_relu", "flatten_shape"),
            ("flat",),
            name="flatten",
        ),
        _node(
            "MatMul",
            ("flat", "fc1_weight"),
            ("fc1_mm",),
            name="fc1_matmul",
        ),
        _node("Add", ("fc1_mm", "fc1_bias"), ("fc1_pre",), name="fc1_add"),
        _node("Relu", ("fc1_pre",), ("fc1",), name="fc1_relu"),
        _node(
            "MatMul",
            ("fc1", "fc2_weight"),
            ("fc2_mm",),
            name="fc2_matmul",
        ),
        _node("Add", ("fc2_mm", "fc2_bias"), ("logits",), name="fc2_add"),
        _node("Softmax", ("logits",), ("probabilities",), name="softmax"),
    )
    initializers = (
        _tensor_proto("conv1_weight", np.asarray(weights["conv1_weight"]), _FLOAT),
        _tensor_proto("conv1_bias", np.asarray(weights["conv1_bias"]), _FLOAT),
        _tensor_proto("conv2_weight", np.asarray(weights["conv2_weight"]), _FLOAT),
        _tensor_proto("conv2_bias", np.asarray(weights["conv2_bias"]), _FLOAT),
        _tensor_proto("flatten_shape", np.asarray([1, 784], dtype=np.int64), _INT64),
        _tensor_proto("fc1_weight", np.asarray(weights["fc1_weight"]), _FLOAT),
        _tensor_proto("fc1_bias", np.asarray(weights["fc1_bias"]), _FLOAT),
        _tensor_proto("fc2_weight", np.asarray(weights["fc2_weight"]), _FLOAT),
        _tensor_proto("fc2_bias", np.asarray(weights["fc2_bias"]), _FLOAT),
    )
    graph = bytearray()
    for node in nodes:
        graph += _bytes_field(1, node)
    graph += _string_field(2, "skill_symbol_cnn")
    for initializer in initializers:
        graph += _bytes_field(5, initializer)
    graph += _bytes_field(11, _value_info("image", (1, 1, 28, 28)))
    graph += _bytes_field(12, _value_info("probabilities", (1, 4)))

    model = bytearray()
    model += _int_field(1, 8)  # IR version
    model += _string_field(2, "uma-training-assistant")
    model += _string_field(3, "1")
    model += _bytes_field(7, bytes(graph))
    # OpsetImport(domain="", version=13)
    model += _bytes_field(8, _int_field(2, 13))
    return bytes(model)
