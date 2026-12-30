using System;

namespace HindsightDesktop
{
    internal static class DesktopPolicy
    {
        internal static string Command(Uri home, string source, string current, string message)
        {
            if (!IsLocal(home,source) || !IsLocal(home,current) || String.IsNullOrEmpty(message)) return null;
            switch (message)
            {
                case "hs-desktop:back": return "back";
                case "hs-desktop:forward": return "forward";
                case "hs-desktop:reload": return "reload";
                case "hs-desktop:services": return "services";
                case "hs-desktop:header-ready": return "header-ready";
                case "hs-desktop:header-missing": return "header-missing";
                default: return null;
            }
        }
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
