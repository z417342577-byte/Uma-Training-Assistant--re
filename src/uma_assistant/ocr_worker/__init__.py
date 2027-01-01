"""Isolated local OCR worker package.

This package is imported only by the worker process.  The main application
must not import ``rapidocr``, ``onnxruntime`` or any module from this package.
"""
