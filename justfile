# Runtime modules staged into rendered branches.

mod check-kernel 'scripts/just/check-kernel.just'
mod image 'scripts/just/image.just'
mod install 'scripts/just/install.just'
mod kola 'scripts/just/kola.just'
mod promote 'scripts/just/promote.just'
mod provider 'scripts/just/provider.just'
mod sig 'scripts/just/sig.just'

# Host-side modules; optional so rendered branches only stage runtime modules.

mod? dispatch 'scripts/just/dispatch.just'
mod? kernel 'scripts/just/kernel.just'
mod? render 'scripts/just/render.just'
mod? scos-base 'scripts/just/scos-base.just'
mod? stage 'scripts/just/stage.just'
