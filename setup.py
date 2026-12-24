from pathlib import Path
from runpy import run_path

from setuptools import setup

setup(
    name='cloudsigma',
    version=run_path('src/cloudsigma/version.py')['__version__'],
    python_requires='>=3.10,<3.15',
    packages=['cloudsigma'],
    package_dir={'': 'src'},
    author='CloudSigma AG',
    author_email='dev-support@cloudsigma.com',
    url='https://github.com/cloudsigma/pycloudsigma',
    project_urls={'Documentation': 'https://docs.cloudsigma.com/en/latest/'},
    license='BSD-3-Clause',
    install_requires=Path('requirements.txt').read_text(encoding='utf-8').splitlines(),
    description='Official Python SDK for the CloudSigma API',
    keywords=['cloud', 'cloudsigma', 'api', 'cloud computing'],
    classifiers=[
        'Programming Language :: Python :: 3 :: Only',
        'Programming Language :: Python :: 3.10',
        'Programming Language :: Python :: 3.11',
        'Programming Language :: Python :: 3.12',
        'Programming Language :: Python :: 3.13',
        'Programming Language :: Python :: 3.14',
        'License :: OSI Approved :: BSD License',
        'Intended Audience :: System Administrators',
        'Intended Audience :: Developers',
    ],
    long_description=Path('README.md').read_text(encoding='utf-8'),
    long_description_content_type='text/markdown',
)
