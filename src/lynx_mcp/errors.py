"""Erreur unique du paquet : un message lisible, un code et le drapeau « incertain »."""


class LynxError(Exception):
    """Échec d'un échange avec LYNX.

    `uncertain` vaut True quand une écriture a peut-être été appliquée : il faut relire le projet
    avant de décider quoi que ce soit, et ne jamais renvoyer la même écriture automatiquement.
    """

    def __init__(self, message: str, code: str = "failed", uncertain: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.uncertain = uncertain
