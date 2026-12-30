import setuptools

with open("README.rst") as f:
    long_description = f.read()

setuptools.setup(
    name="pytest-twisted",
    version="1.14.3",
    description="A twisted plugin for pytest.",
    long_description=long_description,
    long_description_content_type="text/x-rst",
    author="Ralf Schmitt, Kyle Altendorf, Victor Titor",
    author_email="sda@fstab.net",
    url="https://github.com/pytest-dev/pytest-twisted",
    packages=setuptools.find_packages('src'),
    package_dir={'': 'src'},
    py_modules=["pytest_twisted_plugin"],
    python_requires=(
        '>=2.7,!=3.0.*,!=3.1.*,!=3.2.*,!=3.3.*,!=3.4.*,!=3.5.*,'
        '!=3.6.*,!=3.7.*,!=3.8.*,!=3.9.*,!=3.10.*'
    ),
    install_requires=["greenlet", "pytest>=2.3", "decorator"],
    extras_require={
        "dev": ["pre-commit", "black"],
        "pyqt5": ["qt5reactor[pyqt5]>=0.6.2"],
        "pyqt6": [
            "qt-reactor>=0.6.1",
            "PyQt6",
            "pywin32; sys_platform == 'win32'",
        ],
        "pyside6": [
            "qt-reactor>=0.6.1",
            "PySide6",
            "pywin32; sys_platform == 'win32'",
        ],
    },
    classifiers=[
        "Development Status :: 5 - Production/Stable",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: BSD License",
        "Operating System :: OS Independent",
        "Programming Language :: Python",
        "Topic :: Software Development :: Testing",
        "Programming Language :: Python :: 2",
        "Programming Language :: Python :: 2.7",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Programming Language :: Python :: 3.14",
        "Programming Language :: Python :: 3.15",
        "Programming Language :: Python :: Implementation :: CPython",
        "Programming Language :: Python :: Implementation :: PyPy",
    ],
    entry_points={"pytest11": ["twisted = pytest_twisted_plugin"]},
)
