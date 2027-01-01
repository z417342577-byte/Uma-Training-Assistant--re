from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np

from uma_assistant.ocr_worker.symbol_preprocess import SYMBOL_INPUT_SIZE


def softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - logits.max(axis=1, keepdims=True)
    values = np.exp(shifted)
    return values / values.sum(axis=1, keepdims=True)


def _im2col(x: np.ndarray, *, stride: int = 2, padding: int = 1) -> tuple[np.ndarray, int, int]:
    n, channels, height, width = x.shape
    output_h = (height + 2 * padding - 3) // stride + 1
    output_w = (width + 2 * padding - 3) // stride + 1
    padded = np.pad(x, ((0, 0), (0, 0), (padding, padding), (padding, padding)))
    windows = np.lib.stride_tricks.sliding_window_view(padded, (3, 3), axis=(2, 3))
    windows = windows[:, :, ::stride, ::stride][:, :, :output_h, :output_w]
    columns = windows.transpose(0, 2, 3, 1, 4, 5).reshape(n * output_h * output_w, -1)
    return columns, output_h, output_w


def _col2im(
    columns: np.ndarray,
    input_shape: tuple[int, int, int, int],
    output_h: int,
    output_w: int,
    *,
    stride: int = 2,
    padding: int = 1,
) -> np.ndarray:
    n, channels, height, width = input_shape
    reshaped = columns.reshape(n, output_h, output_w, channels, 3, 3)
    padded = np.zeros(
        (n, channels, height + 2 * padding, width + 2 * padding),
        dtype=np.float32,
    )
    for kernel_y in range(3):
        for kernel_x in range(3):
            target_y = kernel_y + stride * np.arange(output_h)
            target_x = kernel_x + stride * np.arange(output_w)
            padded[
                :,
                :,
                target_y[:, None],
                target_x[None, :],
            ] += reshaped[:, :, :, :, kernel_y, kernel_x].transpose(0, 3, 1, 2)
    return padded[:, :, padding : padding + height, padding : padding + width]


def _forward_cnn(x: np.ndarray, params: list[np.ndarray]) -> tuple[np.ndarray, tuple]:
    w1, b1, w2, b2, w3, b3, w4, b4 = params
    cols1, h1, w_1 = _im2col(x)
    conv1 = (
        cols1 @ w1.reshape(w1.shape[0], -1).T + b1
    ).reshape(len(x), h1, w_1, -1).transpose(0, 3, 1, 2)
    relu1 = np.maximum(conv1, 0.0)
    cols2, h2, w_2 = _im2col(relu1)
    conv2 = (
        cols2 @ w2.reshape(w2.shape[0], -1).T + b2
    ).reshape(len(x), h2, w_2, -1).transpose(0, 3, 1, 2)
    relu2 = np.maximum(conv2, 0.0)
    flat = relu2.reshape(len(x), -1)
    hidden_pre = flat @ w3 + b3
    hidden = np.maximum(hidden_pre, 0.0)
    logits = hidden @ w4 + b4
    cache = (
        cols1,
        h1,
        w_1,
        conv1,
        relu1,
        cols2,
        h2,
        w_2,
        conv2,
        relu2,
        flat,
        hidden_pre,
        hidden,
    )
    return logits, cache


def predict_symbol_cnn(weights: dict[str, np.ndarray], features: np.ndarray) -> np.ndarray:
    params = [
        weights["conv1_weight"],
        weights["conv1_bias"],
        weights["conv2_weight"],
        weights["conv2_bias"],
        weights["fc1_weight"],
        weights["fc1_bias"],
        weights["fc2_weight"],
        weights["fc2_bias"],
    ]
    images = np.asarray(features, dtype=np.float32).reshape(
        -1,
        1,
        SYMBOL_INPUT_SIZE,
        SYMBOL_INPUT_SIZE,
    )
    output = np.empty((len(images), 4), dtype=np.float32)
    for start in range(0, len(images), 256):
        logits, _cache = _forward_cnn(images[start : start + 256], params)
        output[start : start + 256] = softmax(logits)
    return output


def train_symbol_cnn(
    features: np.ndarray,
    labels: np.ndarray,
    *,
    epochs: int = 20,
    seed: int = 20270102,
    batch_size: int = 64,
    progress: Callable[[int, float], None] | None = None,
) -> dict[str, np.ndarray]:
    images = np.asarray(features, dtype=np.float32).reshape(
        -1,
        1,
        SYMBOL_INPUT_SIZE,
        SYMBOL_INPUT_SIZE,
    )
    labels = np.asarray(labels, dtype=np.int64)
    rng = np.random.default_rng(seed)
    params = [
        rng.normal(0, math.sqrt(2.0 / 9), (8, 1, 3, 3)).astype(np.float32),
        np.zeros(8, dtype=np.float32),
        rng.normal(0, math.sqrt(2.0 / (8 * 9)), (16, 8, 3, 3)).astype(np.float32),
        np.zeros(16, dtype=np.float32),
        rng.normal(0, math.sqrt(2.0 / (16 * 7 * 7)), (16 * 7 * 7, 40)).astype(np.float32),
        np.zeros(40, dtype=np.float32),
        rng.normal(0, math.sqrt(1.0 / 40), (40, 4)).astype(np.float32),
        np.zeros(4, dtype=np.float32),
    ]
    moments = [np.zeros_like(item) for item in params]
    velocities = [np.zeros_like(item) for item in params]
    class_counts = np.bincount(labels, minlength=4).astype(np.float32)
    class_weights = (
        len(labels) / (4.0 * np.maximum(class_counts, 1.0))
    ).astype(np.float32)
    order = np.arange(len(labels))
    step = 0
    for epoch in range(max(1, int(epochs))):
        rng.shuffle(order)
        learning_rate = 0.008 * (
            0.5 * (1.0 + math.cos(math.pi * epoch / max(epochs, 1)))
        ) + 0.0005
        correct = 0
        for start in range(0, len(order), batch_size):
            batch = order[start : start + batch_size]
            xb = images[batch]
            yb = labels[batch]
            logits, cache = _forward_cnn(xb, params)
            (
                cols1,
                h1,
                w_1,
                conv1,
                relu1,
                cols2,
                h2,
                w_2,
                conv2,
                relu2,
                flat,
                hidden_pre,
                hidden,
            ) = cache
            probs = softmax(logits)
            correct += int((probs.argmax(axis=1) == yb).sum())
            grad_logits = probs
            grad_logits[np.arange(len(yb)), yb] -= 1.0
            grad_logits *= class_weights[yb, None]
            grad_logits /= len(yb)
            w1, _b1, w2, _b2, w3, _b3, w4, _b4 = params
            grad_w4 = hidden.T @ grad_logits
            grad_b4 = grad_logits.sum(axis=0)
            grad_hidden = (grad_logits @ w4.T) * (hidden_pre > 0.0)
            grad_w3 = flat.T @ grad_hidden
            grad_b3 = grad_hidden.sum(axis=0)
            grad_flat = grad_hidden @ w3.T
            grad_relu2 = grad_flat.reshape(relu2.shape)
            grad_conv2 = grad_relu2 * (conv2 > 0.0)
            grad_conv2_flat = grad_conv2.transpose(0, 2, 3, 1).reshape(-1, 16)
            grad_w2 = (grad_conv2_flat.T @ cols2).reshape(w2.shape)
            grad_b2 = grad_conv2_flat.sum(axis=0)
            grad_cols2 = grad_conv2_flat @ w2.reshape(16, -1)
            grad_relu1 = _col2im(grad_cols2, relu1.shape, h2, w_2)
            grad_conv1 = grad_relu1 * (conv1 > 0.0)
            grad_conv1_flat = grad_conv1.transpose(0, 2, 3, 1).reshape(-1, 8)
            grad_w1 = (grad_conv1_flat.T @ cols1).reshape(w1.shape)
            grad_b1 = grad_conv1_flat.sum(axis=0)
            grads = [
                grad_w1,
                grad_b1,
                grad_w2,
                grad_b2,
                grad_w3,
                grad_b3,
                grad_w4,
                grad_b4,
            ]
            step += 1
            for index, (param, grad) in enumerate(zip(params, grads)):
                moments[index] = 0.9 * moments[index] + 0.1 * grad
                velocities[index] = 0.999 * velocities[index] + 0.001 * (grad * grad)
                m_hat = moments[index] / (1.0 - 0.9**step)
                v_hat = velocities[index] / (1.0 - 0.999**step)
                param -= learning_rate * m_hat / (np.sqrt(v_hat) + 1e-8)
        if progress is not None:
            progress(epoch + 1, correct / max(len(labels), 1))
    return {
        "conv1_weight": params[0],
        "conv1_bias": params[1],
        "conv2_weight": params[2],
        "conv2_bias": params[3],
        "fc1_weight": params[4],
        "fc1_bias": params[5],
        "fc2_weight": params[6],
        "fc2_bias": params[7],
    }


def classification_metrics(probabilities: np.ndarray, labels: np.ndarray) -> dict[str, object]:
    predictions = probabilities.argmax(axis=1)
    labels = np.asarray(labels, dtype=np.int64)
    confusion = np.zeros((4, 4), dtype=int)
    for expected, predicted in zip(labels, predictions, strict=True):
        confusion[int(expected), int(predicted)] += 1
    accuracy = float((predictions == labels).mean()) if len(labels) else 0.0
    return {
        "sample_count": int(len(labels)),
        "accuracy": accuracy,
        "confusion": confusion.tolist(),
    }
