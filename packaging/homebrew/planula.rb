# Homebrew formula for a tap: https://github.com/eno1dog/homebrew-tap
#
#   brew tap eno1dog/tap
#   brew install planula
#
# `url`/`sha256` point at the sdist attached to the GitHub Release. Fill the
# digest from the release build (SOURCE_DATE_EPOCH makes it deterministic):
#   shasum -a 256 planula-0.1.0.tar.gz
#
# Dependencies are pinned here because Homebrew installs with --no-deps. The
# three compiled packages (libtorrent, pydantic-core, cffi) are wheels: there
# is no Rust/Boost toolchain on a user's machine, and libtorrent has no sdist
# that builds without one. `brew update-python-resources` regenerates the pure
# Python blocks; keep the wheels in sync by hand when bumping versions.

class Planula < Formula
  include Language::Python::Virtualenv

  desc "Open-weight AI models, distributed by BitTorrent v2 swarm"
  homepage "https://planula.dev"
  url "https://github.com/eno1dog/Planula/releases/download/v0.1.0/planula-0.1.0.tar.gz"
  # PLACEHOLDER sha256: fill from the published sdist's SHA256SUMS before `brew` works.
  sha256 "0000000000000000000000000000000000000000000000000000000000000000"
  license "Apache-2.0"

  head "https://github.com/eno1dog/Planula.git", branch: "main"

  # libtorrent ships macOS wheels only for CPython 3.13 today, and Planula's
  # metadata caps requires-python at <3.14 for that reason.
  depends_on "libsodium" # PyNaCl links against it instead of vendoring a copy
  depends_on :macos
  depends_on "python@3.13"

  pypi_packages exclude_packages: ["libtorrent", "pydantic-core", "cffi"]

  resource "annotated-doc" do
    url "https://files.pythonhosted.org/packages/0f/6e/a61e86e43bb6039b31a33a8f5fba76fe1cdacf3661e7b9756d4ff1b28cdc/annotated_doc-0.0.6.tar.gz"
    sha256 "7969bb69912085b2285849c0dcac0b4b374fd180c13cf10a87f284ffcf347bbf"
  end

  resource "annotated-types" do
    url "https://files.pythonhosted.org/packages/5f/56/a8120250d128bed162cd73c76d45f6ef9991f3e068f62a8ee060afa3104a/annotated_types-0.8.0.tar.gz"
    sha256 "13b2beaad985e05e2d6407ee4c4f35590b11f8d693a258a561055cac8f64cab7"
  end

  resource "hatchling" do
    url "https://files.pythonhosted.org/packages/7a/f1/e47b937226ae3b093bbd0132eb0b7ee5bfad12c2b5324afd10ae49946b05/hatchling-1.33.0.tar.gz"
    sha256 "4c422bd4d554fcff5de5b73e9596f85e41e9f97f7e553d8f7595ecb31a627bef"
  end

  resource "markdown-it-py" do
    url "https://files.pythonhosted.org/packages/16/fc/cee2c45553c9a9bf77d8b0c391560c556d7ed756b1f0bb35eb5d48db09ea/markdown_it_py-4.3.0.tar.gz"
    sha256 "91a58fa5b72c71a40cf7177250fd767480d7a2bb3ac426ccfb76fb90305fdaaa"
  end

  resource "mdurl" do
    url "https://files.pythonhosted.org/packages/d6/54/cfe61301667036ec958cb99bd3efefba235e65cdeb9c84d24a8293ba1d90/mdurl-0.1.2.tar.gz"
    sha256 "bb413d29f5eea38f31dd4754dd7377d4465116fb207585f97bf925588687c1ba"
  end

  resource "packaging" do
    url "https://files.pythonhosted.org/packages/c3/75/ffb1dc0ed12352139fb4ca0e3fde4325a23e3d0f3f40efe89717bc4f557b/packaging-26.4.tar.gz"
    sha256 "c4b671c41ddb9bf26e543c37723610d28fb6bf7affc4da17cf048d419d2c062a"
  end

  resource "pathspec" do
    url "https://files.pythonhosted.org/packages/5a/82/42f767fc1c1143d6fd36efb827202a2d997a375e160a71eb2888a925aac1/pathspec-1.1.1.tar.gz"
    sha256 "17db5ecd524104a120e173814c90367a96a98d07c45b2e10c2f3919fff91bf5a"
  end

  resource "pluggy" do
    url "https://files.pythonhosted.org/packages/bf/db/7fc19e6f2dc92a966727031389fc2e08b558f0f25eb7403c1119ad4713cd/pluggy-1.7.0.tar.gz"
    sha256 "d1eaa46ebb595891b860ab086b4d09c8588af65ebd4361b8e8f4bb8920b90ba8"
  end

  resource "pycparser" do
    url "https://files.pythonhosted.org/packages/cb/27/eeb9f307bf07060f3d9f9aa0fb8c15b01bdfded0a941e4b2719c7f94cacd/pycparser-3.12.tar.gz"
    sha256 "f03387877eab82ce01bbdfd0ba7252ee55a90b1c708d5129e2ce915475cf1db6"
  end

  resource "pydantic" do
    url "https://files.pythonhosted.org/packages/b4/fc/1203d011145c98ddce3cd2f505bb54375ef8d43223053df6bfcf3c746f46/pydantic-2.14.3.tar.gz"
    sha256 "1054f237f4d4733e5a30e1e2333bd33a2004ab9ab1510bd053a9a31bb48e232d"
  end

  resource "pygments" do
    url "https://files.pythonhosted.org/packages/49/2e/ced460408999b33da6b31b0021b0f37d329e202d4169aeb164493778f25b/pygments-2.21.0.tar.gz"
    sha256 "610ca751c9bc2492b38eb9a38a7fbc93edbbb2d7182edaf34e66ae493dee5c8c"
  end

  resource "pynacl" do
    url "https://files.pythonhosted.org/packages/d9/9a/4019b524b03a13438637b11538c82781a5eda427394380381af8f04f467a/pynacl-1.6.2.tar.gz"
    sha256 "018494d6d696ae03c7e656e5e74cdfd8ea1326962cc401bcf018f1ed8436811c"
  end

  resource "rfc8785" do
    url "https://files.pythonhosted.org/packages/ef/2f/fa1d2e740c490191b572d33dbca5daa180cb423c24396b856f5886371d8b/rfc8785-0.1.4.tar.gz"
    sha256 "e545841329fe0eee4f6a3b44e7034343100c12b4ec566dc06ca9735681deb4da"
  end

  resource "rich" do
    url "https://files.pythonhosted.org/packages/c0/8f/0722ca900cc807c13a6a0c696dacf35430f72e0ec571c4275d2371fca3e9/rich-15.0.0.tar.gz"
    sha256 "edd07a4824c6b40189fb7ac9bc4c52536e9780fbbfbddf6f1e2502c31b068c36"
  end

  resource "shellingham" do
    url "https://files.pythonhosted.org/packages/58/15/8b3609fd3830ef7b27b655beb4b4e9c62313a4e8da8c676e142cc210d58e/shellingham-1.5.4.tar.gz"
    sha256 "8dbca0739d487e5bd35ab3ca4b36e11c4078f3a234bfce294b0a0291363404de"
  end

  resource "trove-classifiers" do
    url "https://files.pythonhosted.org/packages/bf/93/af436dfaa845cab5d96f0adbc1e4f3730532d37fa249e4eb796fb1d7fc82/trove_classifiers-2026.9.21.13.tar.gz"
    sha256 "0a9ebc8d4e2f3e8a22848c5258033035bec17a3012ac3fea16dbaa764489eb71"
  end

  resource "typer" do
    url "https://files.pythonhosted.org/packages/6c/aa/0de7986aa1fa856adb961c67345189b97d13f6e250b34ba68884df865f07/typer-0.29.1.tar.gz"
    sha256 "ab6eb3880bf67ce96147734717f9ec333c06f66e361f3ea947d0be43da39f242"
  end

  resource "typing-extensions" do
    url "https://files.pythonhosted.org/packages/f6/cc/6253133b5bb138fc3306cebfbda2c520f545d36b5be2c7255cc528bb45d6/typing_extensions-4.16.0.tar.gz"
    sha256 "dc983d19a509c94dba722ee6abd33940f7c05a89e243c47e907eb4db6f1a43e5"
  end

  resource "typing-inspection" do
    url "https://files.pythonhosted.org/packages/ff/50/0195198eb1d75bab716bb0a813abea4cc394bfa17a92a189f021a34859af/typing_inspection-0.4.5.tar.gz"
    sha256 "7f16c411e7930dc79596d42ab44672a3fe5f60eb34b781a1647e7872363120c7"
  end

  # Compiled wheels. Pick the slice that matches the bottle's arch.

  resource "cffi" do
    on_arm do
      url "https://files.pythonhosted.org/packages/55/41/4c7042f317b9217502988f0873af87e16ad606dc20f84e546e3e6ce9764c/cffi-2.1.1-cp313-cp313-macosx_11_0_arm64.whl"
      sha256 "19ee6127ee34de7d83ce3d371ebc5ed91addbdcc39f9ab15ce4eb35a4e534971"
    end

    on_intel do
      url "https://files.pythonhosted.org/packages/a7/46/2e5fdde8555706dd98139a910ca11be02809f3f605ce956f655d0214e100/cffi-2.1.1-cp313-cp313-macosx_10_15_x86_64.whl"
      sha256 "9d2055050ea716bd38b7f7f1579c275386646b4894c155a3e2f3cd62ed41b7c6"
    end
  end

  resource "pydantic-core" do
    on_arm do
      url "https://files.pythonhosted.org/packages/90/a9/fc89a632331882c4cb91b949003418e6f5085ddcf2c9b875d499682bca91/pydantic_core-2.50.4-cp313-cp313-macosx_11_0_arm64.whl"
      sha256 "1239daaf063e62213ca1f34d96663900bd7510c42a786e843fd328af70e46445"
    end

    on_intel do
      url "https://files.pythonhosted.org/packages/1b/21/39f8d97e7ea8e3083606ee9bb1d7f3ec70ded780bb6a872aad76c7eb08b2/pydantic_core-2.50.4-cp313-cp313-macosx_10_12_x86_64.whl"
      sha256 "0f87ae9db5ba8d8de40dcb93982cf8dd544e6552a80d3345af51941cc2146b80"
    end
  end

  resource "libtorrent" do
    on_arm do
      url "https://files.pythonhosted.org/packages/f6/2d/bff732cf53b32a32c3ece0e4868844138342871dd061f6b944264ee37a66/libtorrent-2.1.3-cp313-cp313-macosx_15_0_arm64.whl"
      sha256 "e1c7c9272d497c5bfa0780a3a5e00e607869a77f5cecb31b27cab2f0b2aef3b9"
    end

    on_intel do
      url "https://files.pythonhosted.org/packages/cb/b4/c6cedc4254801d21edf1be838cc4e27e3c17cea2ffbce647592c0cb93fc7/libtorrent-2.1.3-cp313-cp313-macosx_15_0_x86_64.whl"
      sha256 "2b8d22638517aa714f946ac6f48b1f3e8b547a88b96fccf724a3f7930696a85c"
    end
  end

  def install
    # Link PyNaCl against Homebrew's libsodium rather than compiling a vendored
    # copy; audit requires the dependency to be declared and used.
    ENV["SODIUM_INSTALL"] = "system"
    venv = virtualenv_create(libexec, formula_opt_bin("python@3.13")/"python3.13")

    # Homebrew extracts a .whl resource as a directory, and pip will not install
    # an unpacked wheel. Hand pip the downloaded wheel itself. This also puts
    # cffi in place before PyNaCl's sdist build imports it.
    #
    # Do not call `fetch` here: install steps run under Homebrew's sandbox,
    # which hides HOMEBREW_LOCKS, so a download lock fails with EEXIST.
    # Resources are fetched before install, so cached_download is enough.
    # Copy under the wheel's real filename: pip rejects Homebrew's
    # "<sha256>--name-version.whl" cache names.
    wheels = prefix/"wheels"
    prebuilt = %w[cffi pydantic-core libtorrent]
    prebuilt.each do |name|
      cached = resource(name).cached_download
      raise "#{name} wheel is missing; run `brew fetch --build-from-source planula`" unless cached.exist?

      target = wheels/cached.basename.to_s.sub(/\A\h{64}--/, "")
      target.dirname.mkpath
      cp cached, target
      venv.pip_install target
    end
    rm_r wheels

    venv.pip_install resources.reject { |r| r.test? || prebuilt.include?(r.name) }
    venv.pip_install_and_link buildpath
  end

  def caveats
    <<~EOS
      Planula keeps state in ~/.planula by default. To use a different
      location, set PLANULA_HOME.

      Start a node:
        planula daemon          # transfers + seeding
        planula web --catalog ~/.planula/catalog

      Check the install:
        planula doctor
    EOS
  end

  service do
    run [opt_bin/"planula", "daemon", "--bind", "127.0.0.1", "--port", "7337"]
    keep_alive true
    working_dir var
    log_path var/"log/planula.log"
    error_log_path var/"log/planula.log"
    environment_variables PLANULA_HOME: var/"planula", HF_HOME: var/"planula/hf"
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/planula --version")
    # The native engine must import from the wheel...
    system libexec/"bin/python", "-c", "import libtorrent, nacl.signing; print(libtorrent.version)"
    # ...and doctor must degrade gracefully, never traceback, with no daemon.
    system bin/"planula", "doctor", "--json"
  end
end
