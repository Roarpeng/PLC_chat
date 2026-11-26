"""Deterministic station compiler: YAML workspace -> AF three-layer SCL.

纯算法、零 LLM、零博途依赖。输入是 ``af-workspace/`` 下的纯文本文件，
输出是可以直接拿去博途编译的 SCL，以及报警表、信号表和块哈希清单。
"""
