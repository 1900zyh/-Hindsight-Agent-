using System;

namespace HindsightDesktop
{
    internal static class DesktopPolicy
    {
        internal static bool IsLocal(Uri home, string address)
        {
            Uri uri;
            return Uri.TryCreate(address, UriKind.Absolute, out uri) && uri.Scheme == home.Scheme
                && String.Equals(uri.IdnHost, home.IdnHost, StringComparison.OrdinalIgnoreCase)
                && uri.Port == home.Port && String.IsNullOrEmpty(uri.UserInfo);
        }

        internal static bool IsExternal(string address)
        {
            Uri uri;
            return Uri.TryCreate(address, UriKind.Absolute, out uri) &&
                (uri.Scheme == Uri.UriSchemeHttps || uri.Scheme == Uri.UriSchemeHttp) &&
                !uri.IsLoopback && String.IsNullOrEmpty(uri.UserInfo);
        }
    }
}
